#!/usr/bin/env bash
# CareerPilot AI - stop the production stack. Data is kept.
#
#   scripts/stop.sh            stop the containers (start again with scripts/start.sh)
#   scripts/stop.sh --down     also remove the containers and networks; named volumes (database, documents,
#                              certificates, metrics) are kept
#
# Containers get time to finish: the API drains requests for 25 s and the worker finishes running activities.
# Deleting the volumes is deliberately not offered here; it destroys the installation's data.
# shellcheck source=scripts/_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

down=0
for arg in "$@"; do
  case "${arg}" in
    --down) down=1 ;;
    -h|--help) sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: ${arg}" ;;
  esac
done

require_docker
require_env_file
if [ "${down}" -eq 1 ]; then
  compose down --remove-orphans
  say "containers and networks removed; volumes kept"
else
  compose stop
  say "stopped; volumes and containers kept"
fi
