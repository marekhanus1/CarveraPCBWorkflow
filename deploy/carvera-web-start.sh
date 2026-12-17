#!/usr/bin/env bash
# Spustí Carvera Controller + carvera_web hub, pokud ještě neběží (jedna instance: PID soubor + flock).
# Pokud je nainstalovaná systemd --user jednotka carvera-web.service, použije systemctl --user start.
# Bez systemd jako init (např. MX Linux se sysvinit) vždy setsid nohup + PID soubor (automaticky).
# Odmítne (exit 1), když na portu už běží něco, co skript nespravuje.
set -u
# shellcheck source-path=SCRIPTDIR source=common.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
usage() { echo "Použití: $(basename "$0") [volby] [-- argumenty launcheru]"; usage_common; }
parse_args "$@"
do_start
