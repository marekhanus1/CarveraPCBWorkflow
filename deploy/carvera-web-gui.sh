#!/usr/bin/env bash
# Ikony na ploše / v menu pro Carvera HUB (Carvera Controller Community + carvera_web) – bez terminálu.
#
#   carvera-web-gui.sh open      „Carvera HUB“: spustí hub, pokud neběží (carvera-web-start.sh), a otevře web
#                                v prohlížeči (CARVERA_WEB_OPEN_URL, výchozí http://localhost:<port>)
#   carvera-web-gui.sh restart   „Carvera HUB – restartovat“: carvera-web-restart.sh + výsledek v okně
#   carvera-web-gui.sh stop      „Carvera HUB – zastavit“: carvera-web-stop.sh + výsledek v okně
#
# Výsledky restart / stop (návratové kódy skriptů, viz deploy/README.md):
#   0  hotovo -> informace
#   2  stroj pracuje (úloha, výměna nástroje, přenos, generování) -> chyba s důvody; vynutit NEJDE
#   3  stav nelze ověřit (typicky zamrzlý / neodpovídající Controller) -> varování s volbou
#      „Zrušit“ (výchozí) / „Vynutit restart|zastavení“. Teprve po kliknutí na „Vynutit …“ se skript
#      spustí znovu s --force. To je výslovný souhlas uživatele u stroje (pravidlo „--force jen se
#      souhlasem uživatele“); bez okna s dotazem (jen notify-send / nic) se --force nikdy nepoužije.
#   jiné -> chyba s koncem výstupu a cestou k logu
# Okna: zenity, jinak yad, jinak notify-send (bez dotazu), jinak xmessage; CARVERA_GUI_DIALOG=
# zenity|yad|notify|xmessage|none vynutí jednu variantu. Akce se zapisují do carvera_web/logs/gui.log.
# Jen jedna akce naráz (zámek carvera_web/run/gui.lock).
# Testy: CARVERA_GUI_START / CARVERA_GUI_RESTART / CARVERA_GUI_STOP (skripty), CARVERA_GUI_BROWSER (příkaz).
set -u
# shellcheck source-path=SCRIPTDIR source=common.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"

ACTION="${1:-}"
case "$ACTION" in
    open|restart|stop) ;;
    -h|--help) sed -n '2,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Použití: $(basename "$0") open|restart|stop" >&2; exit 1 ;;
esac

START_SH="${CARVERA_GUI_START:-$REPO_ROOT/deploy/carvera-web-start.sh}"
RESTART_SH="${CARVERA_GUI_RESTART:-$REPO_ROOT/deploy/carvera-web-restart.sh}"
STOP_SH="${CARVERA_GUI_STOP:-$REPO_ROOT/deploy/carvera-web-stop.sh}"
OPEN_URL="${CARVERA_WEB_OPEN_URL:-http://localhost:$PORT}"
GUI_LOG="$LOG_DIR/gui.log"
TITLE="Carvera HUB"

mkdir -p "$LOG_DIR" 2>/dev/null || true
OUT="$(mktemp "${TMPDIR:-/tmp}/carvera-web-gui.XXXXXX")" || exit 1
trap 'rm -f "$OUT"' EXIT

log() { printf '%s [%s] %s\n' "$(date '+%F %T')" "$ACTION" "$*" >> "$GUI_LOG" 2>/dev/null || true; }

# ------------------------------------------------------------------------------------------ dialogs

pick_dialog() {
    local want="${CARVERA_GUI_DIALOG:-auto}" c
    if [[ "$want" != auto ]]; then printf '%s' "$want"; return; fi
    for c in zenity yad; do
        command -v "$c" >/dev/null 2>&1 && { printf '%s' "$c"; return; }
    done
    command -v notify-send >/dev/null 2>&1 && { printf 'notify'; return; }
    command -v xmessage >/dev/null 2>&1 && { printf 'xmessage'; return; }
    printf 'none'
}
DIALOG="$(pick_dialog)"

# zenity / yad interpret Pango markup
_markup() { local t="${1//&/&amp;}"; t="${t//</&lt;}"; printf '%s' "${t//>/&gt;}"; }

# msg KIND(info|warning|error) TEXT
msg() {
    local kind="$1" text="$2" icon="dialog-$1"
    [[ "$kind" == info ]] && icon=dialog-information
    log "okno ($DIALOG, $kind): ${text//$'\n'/ | }"
    case "$DIALOG" in
        zenity) zenity "--$kind" --title="$TITLE" --width=560 --text="$(_markup "$text")" >/dev/null 2>&1 8>&- ;;
        yad) yad --title="$TITLE" --image="$icon" --width=560 --center --on-top --wrap \
                 --text="$(_markup "$text")" --button="OK:0" >/dev/null 2>&1 8>&- ;;
        notify)
            local urg=normal
            [[ "$kind" == info ]] || urg=critical
            timeout 5 notify-send -u "$urg" -i "$icon" "$TITLE" "$text" >/dev/null 2>&1 8>&- ;;
        xmessage) xmessage -center -title "$TITLE" -buttons OK:0 -default OK "$text" >/dev/null 2>&1 8>&- ;;
        *) printf '%s: %s\n' "$TITLE" "$text" >&2 ;;
    esac
    return 0
}

# confirm_force TEXT FORCE_LABEL: 0 only when the user explicitly chose FORCE_LABEL. Default / Esc /
# closing the window / no dialog that can ask = no.
confirm_force() {
    local text="$1" label="$2" rc
    case "$DIALOG" in
        zenity) zenity --question --title="$TITLE" --width=600 --default-cancel --ok-label="$label" \
                    --cancel-label="Zrušit" --text="$(_markup "$text")" >/dev/null 2>&1 8>&-; rc=$? ;;
        yad) yad --title="$TITLE" --image=dialog-warning --width=600 --center --on-top --wrap \
                 --text="$(_markup "$text")" --button="Zrušit:1" --button="$label:0" >/dev/null 2>&1 8>&-; rc=$? ;;
        xmessage) xmessage -center -title "$TITLE" -buttons "Zrusit:1,${label//í/i}:0" -default Zrusit "$text" \
                    >/dev/null 2>&1 8>&-; rc=$? ;;
        *) msg warning "$text"$'\n\n'"(Bez okna s dotazem nelze vynutit – použij terminál: ${3:-skript} --force.)"
           rc=1 ;;
    esac
    if [[ "$rc" == 0 ]]; then log "uživatel v okně potvrdil: $label"; else log "uživatel zvolil Zrušit (kód $rc)"; fi
    return "$rc"
}

# run_progress TEXT CMD…: run CMD (output -> $OUT) with a pulsating progress window; returns CMD's code.
run_progress() {
    local text="$1" pid rc ppid="" i
    shift
    log "spouštím: $*"
    "$@" > "$OUT" 2>&1 < /dev/null 8>&- &
    pid=$!
    local prog=()
    case "$DIALOG" in
        zenity) prog=(zenity --progress --pulsate --auto-close --no-cancel --title="$TITLE" --width=460 --text="$text") ;;
        yad) prog=(yad --progress --pulsate --auto-close --no-buttons --center --on-top --title="$TITLE" --width=460
                   --text="$text") ;;
        notify) timeout 5 notify-send -i dialog-information "$TITLE" "$text" >/dev/null 2>&1 8>&- || true ;;
    esac
    if [[ ${#prog[@]} -gt 0 ]]; then
        { while kill -0 "$pid" 2>/dev/null; do echo "# $text"; sleep 1; done; echo 100; } 2>/dev/null \
            | "${prog[@]}" >/dev/null 2>&1 8>&- &
        ppid=$!
    fi
    wait "$pid"; rc=$?
    if [[ -n "$ppid" ]]; then
        for ((i = 0; i < 30; i++)); do kill -0 "$ppid" 2>/dev/null || break; sleep 0.1; done
        kill "$ppid" 2>/dev/null || true
        wait "$ppid" 2>/dev/null || true
    fi
    { printf -- '--- výstup (exit %s) ---\n' "$rc"; cat "$OUT"; } >> "$GUI_LOG" 2>/dev/null || true
    log "hotovo: exit $rc"
    return "$rc"
}

reasons() { grep -E '^  - ' "$OUT" | head -n 12; }
tail_out() { grep -v '^\s*$' "$OUT" | tail -n 12; }

open_browser() {
    log "otevírám $OPEN_URL"
    local cmd=()
    if [[ -n "${CARVERA_GUI_BROWSER:-}" ]]; then cmd=("$CARVERA_GUI_BROWSER")
    elif command -v xdg-open >/dev/null 2>&1; then cmd=(xdg-open)
    elif command -v exo-open >/dev/null 2>&1; then cmd=(exo-open --launch WebBrowser)
    else msg error "Nenašel jsem xdg-open ani exo-open – otevři v prohlížeči $OPEN_URL ručně."; return 1
    fi
    setsid "${cmd[@]}" "$OPEN_URL" > /dev/null 2>&1 < /dev/null 8>&- &
    return 0
}

hub_running() { running_pid >/dev/null || systemd_active; }
web_answers() { curl -fsS --max-time 3 -o /dev/null "$(base_url)/api/state" 2>/dev/null; }

# ------------------------------------------------------------------------------------------ actions

do_open() {
    if hub_running; then
        if web_answers; then
            open_browser
            return $?
        fi
        msg warning "Carvera HUB běží, ale web na $(base_url) neodpovídá – Carvera Controller nejspíš zamrzl."$'\n\n'"Použij ikonu \"Carvera HUB – restartovat\"."
        return 3
    fi
    local rc
    run_progress "Spouštím Carvera Controller a webový hub…" "$START_SH"; rc=$?
    if [[ "$rc" == 0 ]]; then
        open_browser
        return $?
    fi
    msg error "Carvera HUB se nepodařilo spustit (kód $rc)."$'\n\n'"$(tail_out)"$'\n\n'"Log: $GUI_LOG, $LOG_DIR/launcher.out"
    return "$rc"
}

# do_safe NAME(restart|stop) SCRIPT
do_safe() {
    local what="$1" script="$2" rc verb done_text force_label
    if [[ "$what" == restart ]]; then
        verb="Restart"; force_label="Vynutit restart"
        done_text="Carvera HUB byl restartován."$'\n\n'"Otevřelo se nové okno Carvera Controlleru. Pokud se ke stroji nepřipojil sám, připoj ho v Controlleru (USB)."
    else
        verb="Zastavení"; force_label="Vynutit zastavení"
        done_text="Carvera HUB je zastavený."$'\n\n'"Znovu ho spustíš ikonou \"Carvera HUB\"."
    fi
    run_progress "$verb Carvera HUB… (může trvat až 2 minuty)" "$script"; rc=$?
    case "$rc" in
        0) msg info "$done_text"; return 0 ;;
        2)
            msg error "$verb ODMÍTNUT – stroj právě pracuje:"$'\n'"$(reasons)"$'\n\n'"Počkej, až stroj dokončí práci (stav Idle), a zkus to znovu. Vynutit to tady záměrně nejde: Controller by ztratil spojení se strojem uprostřed práce."
            return 2 ;;
        3)
            local text
            text="Stav stroje nelze ověřit – Carvera Controller nejspíš ZAMRZL nebo neodpovídá:"$'\n'"$(reasons)"$'\n\n'"Vynutit je bezpečné JEN tehdy, když stroj právě nic nedělá. Podívej se na stroj: neběží úloha, vřeteno stojí, osy se nehýbou, nečeká na výměnu nástroje."$'\n\n'"Pokud stroj pracuje, zvol Zrušit a počkej, až skončí."
            if ! confirm_force "$text" "$force_label" "$script"; then
                log "--force NEpoužit"
                return 3
            fi
            log "uživatel potvrdil vynucení v okně -> $script --force"
            run_progress "$verb Carvera HUB (vynuceně)…" "$script" --force; rc=$?
            if [[ "$rc" == 0 ]]; then msg info "$done_text"; return 0; fi
            msg error "$verb se nepodařil ani vynuceně (kód $rc)."$'\n\n'"$(tail_out)"$'\n\n'"Log: $GUI_LOG"
            return "$rc" ;;
        *)
            msg error "$verb se nepodařil (kód $rc)."$'\n\n'"$(tail_out)"$'\n\n'"Log: $GUI_LOG"
            return "$rc" ;;
    esac
}

RUN_DIR="$(dirname "$PID_FILE")"
mkdir -p "$RUN_DIR" 2>/dev/null || true
if ! exec 8>>"$RUN_DIR/gui.lock" || ! flock -n 8; then
    log "jiná akce ještě běží – končím"
    msg info "Jiná akce Carvera HUB (spuštění / restart / zastavení) ještě probíhá – počkej, až doběhne."
    exit 1
fi
log "start (okna: $DIALOG, DISPLAY=${DISPLAY:-})"
case "$ACTION" in
    open) do_open ;;
    restart) do_safe restart "$RESTART_SH" ;;
    stop) do_safe stop "$STOP_SH" ;;
esac
