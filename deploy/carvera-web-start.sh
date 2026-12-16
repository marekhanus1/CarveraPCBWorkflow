#!/usr/bin/env bash
# Spustí Carvera Controller + carvera_web hub, pokud ještě neběží (jedna instance: PID soubor + flock).
# Pokud je nainstalovaná systemd --user jednotka carvera-web.service, použije systemctl --user start.
set -u
# shellcheck source=deploy/common.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
usage() { echo "Použití: $(basename "$0") [volby] [-- argumenty launcheru]"; usage_common; }
parse_args "$@"
do_start
