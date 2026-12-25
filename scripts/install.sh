#!/usr/bin/env bash
# CareerPilot AI - first installation on a Docker host (Linux, macOS, WSL).
#
#   scripts/install.sh [--no-start] [--no-build]
#
# 1. checks Docker and Docker Compose;
# 2. creates .env from .env.example and fills in freshly generated secrets (master key, database, cache,
#    Temporal and Grafana passwords, one-time bootstrap token). Secrets are never printed. An existing .env is
#    left untouched;
# 3. builds the images and starts the stack (database migrations run before the application starts);
# 4. waits until the application reports ready and prints what to do next.
#
# External actions stay DISABLED (CP_EXTERNAL_ACTIONS=disabled) until you change that yourself.
# shellcheck source=scripts/_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

start=1; build=1
for arg in "$@"; do
  case "${arg}" in
    --no-start) start=0 ;;
    --no-build) build=0 ;;
    -h|--help) sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: ${arg}" ;;
  esac
done

require_docker

random_hex() {  # $1 = number of bytes
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex "$1"
  else od -An -N "$1" -tx1 /dev/urandom | tr -d ' \n'; fi
}
random_base64_32() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -base64 32 | tr -d '\n'
  else head -c 32 /dev/urandom | base64 | tr -d '\n'; fi
}
# Replace the value of KEY only when it is empty or still a CHANGE_ME placeholder.
fill() {
  local key="$1" value="$2" current tmp
  current="$(env_value "${key}")"
  case "${current}" in ""|CHANGE_ME*) ;; *) return 0 ;; esac
  tmp="${CP_ENV_FILE}.tmp.$$"
  if grep -q "^[[:space:]]*${key}[[:space:]]*=" "${CP_ENV_FILE}"; then
    # the value is written by awk from its environment, so it never appears on a command line
    CP_FILL_VALUE="${value}" awk -v key="${key}" '
      $0 ~ "^[[:space:]]*" key "[[:space:]]*=" && !done { print key "=" ENVIRON["CP_FILL_VALUE"]; done = 1; next }
      { print }' "${CP_ENV_FILE}" > "${tmp}"
  else
    cp "${CP_ENV_FILE}" "${tmp}"
    printf '%s=%s\n' "${key}" "${value}" >> "${tmp}"
  fi
  chmod 600 "${tmp}"
  mv "${tmp}" "${CP_ENV_FILE}"
  say "  generated ${key}"
}

if [ -f "${CP_ENV_FILE}" ]; then
  say "${CP_ENV_FILE} exists; keeping it (only empty or CHANGE_ME values are filled in)"
else
  [ -f "${CP_ROOT}/.env.example" ] || die ".env.example is missing from ${CP_ROOT}"
  umask 077
  cp "${CP_ROOT}/.env.example" "${CP_ENV_FILE}"
  say "created ${CP_ENV_FILE} from .env.example"
fi
chmod 600 "${CP_ENV_FILE}"

fill CP_MASTER_KEY "$(random_base64_32)"
fill CP_POSTGRES_PASSWORD "$(random_hex 24)"
fill CP_REDIS_PASSWORD "$(random_hex 24)"
fill CP_TEMPORAL_DB_PASSWORD "$(random_hex 24)"
fill CP_GRAFANA_ADMIN_PASSWORD "$(random_hex 16)"
fill CP_BOOTSTRAP_TOKEN "$(random_hex 24)"

compose config --quiet || die "the Compose configuration does not resolve; check ${CP_ENV_FILE}"

if [ "${build}" -eq 1 ]; then
  say "building images (the first build downloads base images and takes several minutes)"
  compose build
  compose build ops   # the backup / restore tool (profile "ops"), so the first backup does not start with a build
fi

if [ "${start}" -eq 0 ]; then
  say "not starting (--no-start). Start with: scripts/start.sh"
  exit 0
fi

compose up -d
wait_ready 1200

cat <<NEXT

CareerPilot AI is running at $(local_url)

Next steps
  1. Create the first owner account:   scripts/bootstrap-owner.sh
     (registration is closed; the one-time token CP_BOOTSTRAP_TOKEN in ${CP_ENV_FILE} authorises it)
  2. Copy CP_MASTER_KEY from ${CP_ENV_FILE} to a safe place outside this machine.
     It is not part of any backup, and a restored installation cannot read its documents without it.
  3. Take a first backup:              scripts/backup.sh
  4. Operator views (this machine only): Prometheus http://127.0.0.1:4190  Grafana http://127.0.0.1:4191

External actions are disabled: no e-mail is sent, no application is submitted, no job feed is read and no
hosted model is called until you configure an integration and set CP_EXTERNAL_ACTIONS yourself. No such
integration has been verified against a live service. See README.md and DEPLOYMENT.md.
NEXT
