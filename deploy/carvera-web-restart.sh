#!/usr/bin/env bash
# Bezpečný restart Carvera Controller + carvera_web hubu (např. po opravě kódu).
#   1. zeptá se http://127.0.0.1:<port>/api/state, odmítne (exit 2), pokud stroj pracuje
#      (běží úloha / stav mimo Idle/Alarm/Sleep / stav Tool / přenos souboru / generování G-code)
#      nebo (exit 3) když stav nejde spolehlivě ověřit – kromě --force,
#   2. zastaví běžící launcher (systemctl --user stop, nebo SIGINT -> SIGTERM podle PID souboru),
#   3. spustí ho znovu odpojeně (systemctl --user start, nebo setsid nohup s venv pythonem).
# Odmítne (exit 1), když na portu běží něco, co skript nespravuje (bez PID souboru / jednotky),
# nebo fake server (pokud není CARVERA_WEB_ALLOW_FAKE=1).
# --dry-run: jen kontrola + výpis, co by se udělalo.
set -u
# shellcheck source-path=SCRIPTDIR source=common.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
usage() { echo "Použití: $(basename "$0") [volby] [-- argumenty launcheru]"; usage_common; }
parse_args "$@"
if running_pid >/dev/null || systemd_active; then
    check_or_refuse "restart"
    refuse_fake_restart
    if [[ "$DRY_RUN" == 1 ]]; then
        do_stop restart
        say "[dry-run] potom bych spustil: $(start_desc)"
        if ! systemd_active && ! systemd_enabled; then
            require_py || exit 1
            ensure_display report
        fi
        exit 0
    fi
    if systemd_active; then
        check_or_refuse "restart" quiet
        say "systemctl --user restart $UNIT"
        systemctl --user restart "$UNIT" || exit 1
        wait_up ""
        exit $?
    fi
    require_py || exit 1
    do_stop restart || exit $?
else
    refuse_unmanaged_port
    say "launcher neběží – jen ho spustím."
fi
do_start
