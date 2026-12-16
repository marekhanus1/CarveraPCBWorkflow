#!/usr/bin/env bash
# Bezpečný restart Carvera Controller + carvera_web hubu (např. po opravě kódu).
#   1. zeptá se http://127.0.0.1:<port>/api/state, odmítne (exit 2), pokud stroj pracuje
#      (běží úloha / pauza / stav Tool / přenos souboru / generování G-code) – kromě --force,
#   2. zastaví běžící launcher (systemctl --user stop, nebo SIGINT -> SIGTERM podle PID souboru),
#   3. spustí ho znovu odpojeně (systemctl --user start, nebo setsid nohup s venv pythonem).
# --dry-run: jen kontrola + výpis, co by se udělalo.
set -u
# shellcheck source=deploy/common.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
usage() { echo "Použití: $(basename "$0") [volby] [-- argumenty launcheru]"; usage_common; }
parse_args "$@"
if running_pid >/dev/null || systemd_active || curl -fsS --max-time 2 "$(base_url)/api/state" >/dev/null 2>&1; then
    check_or_refuse "restart"
    if [[ "$DRY_RUN" == 1 ]]; then
        do_stop
        say "[dry-run] potom bych spustil: $(start_desc)"
        exit 0
    fi
    if systemd_active; then
        say "systemctl --user restart $UNIT"
        systemctl --user restart "$UNIT" || exit 1
        wait_up ""
        exit $?
    fi
    do_stop || exit $?
else
    say "launcher neběží – jen ho spustím."
fi
do_start
