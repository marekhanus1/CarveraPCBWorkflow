#!/usr/bin/env bash
# Spustí Carvera Controller + carvera_web hub, pokud ještě neběží (jedna instance: PID soubor + flock).
# Pokud je nainstalovaná systemd --user jednotka carvera-web.service, použije systemctl --user start.
# Bez systemd jako init (např. MX Linux se sysvinit) vždy setsid nohup + PID soubor (automaticky).
# Odmítne (exit 1), když na portu už běží něco, co skript nespravuje. Souběžné starty se řadí (zámek).
# --autostart (XDG autostart po přihlášení): výstup do carvera_web/logs/autostart.log, počká na displej
# (CARVERA_WEB_AUTOSTART_DELAY, CARVERA_WEB_DISPLAY_WAIT), při chybě notifikace na ploše.
set -u
# shellcheck source-path=SCRIPTDIR source=common.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
usage() { echo "Použití: $(basename "$0") [volby] [-- argumenty launcheru]"; usage_common; }
parse_args "$@"
if [[ "$AUTOSTART" == 1 ]]; then
    # XDG autostart (~/.config/autostart/carvera-web.desktop): log file, wait for the display, notify on error
    autostart_prepare || { autostart_failed; exit 1; }
    do_start; rc=$?
    [[ "$rc" == 0 ]] || autostart_failed
    exit "$rc"
fi
do_start
