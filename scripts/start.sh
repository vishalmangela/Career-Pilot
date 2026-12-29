#!/usr/bin/env bash
# CareerPilot AI - start (or re-create after a configuration change) the production stack.
#
#   scripts/start.sh [--no-wait]
#
# Database migrations run as a one-shot container before the application starts. Data lives in named volumes
# and is not touched.
# shellcheck source=scripts/_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

wait=1
for arg in "$@"; do
  case "${arg}" in
    --no-wait) wait=0 ;;
    -h|--help) sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: ${arg}" ;;
  esac
done

require_docker
require_env_file
require_no_placeholders
compose up -d
if [ "${wait}" -eq 1 ]; then wait_ready 900; fi
compose ps
