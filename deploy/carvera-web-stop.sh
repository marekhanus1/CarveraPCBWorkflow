#!/usr/bin/env bash
# Bezpečně zastaví Carvera Controller + carvera_web hub. Odmítne (exit 2), pokud stroj pracuje
# (běží / pauza / výměna nástroje / přenos souboru / generování), pokud nedáš --force.
set -u
# shellcheck source=deploy/common.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
usage() { echo "Použití: $(basename "$0") [volby]"; usage_common; }
parse_args "$@"
if ! running_pid >/dev/null && ! systemd_active; then
    say "launcher neběží – není co zastavit."
    exit 0
fi
check_or_refuse "stop"
do_stop
