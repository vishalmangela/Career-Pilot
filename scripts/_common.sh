#!/usr/bin/env bash
# Shared helpers for the CareerPilot AI operations scripts. Sourced, never run directly.
#
# Settings (environment):
#   CP_ENV_FILE          env file to use                    (default: <repository>/.env)
#   CP_COMPOSE_PROJECT   Compose project name               (default: careerpilot)
#   CP_BACKUP_DIR        where backup archives are written  (default: <repository>/backups)
# The scripts only ever address the Compose project named above; they never touch other containers.

set -euo pipefail

CP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CP_ENV_FILE="${CP_ENV_FILE:-${CP_ROOT}/.env}"
CP_COMPOSE_PROJECT="${CP_COMPOSE_PROJECT:-careerpilot}"
CP_COMPOSE_DIR="${CP_ROOT}/infrastructure/docker"

say()  { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

case "${CP_COMPOSE_PROJECT}" in
  careerpilot|careerpilot-*) ;;
  *) die "CP_COMPOSE_PROJECT must be 'careerpilot' or start with 'careerpilot-' (got '${CP_COMPOSE_PROJECT}')" ;;
esac

# Value of KEY in the env file (last assignment wins); empty when the file or the key is missing.
env_value() {
  [ -f "${CP_ENV_FILE}" ] || return 0
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "${CP_ENV_FILE}" | tail -n 1 | tr -d '\r' \
    | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

require_docker() {
  command -v docker >/dev/null 2>&1 || die "Docker is not installed (https://docs.docker.com/engine/install/)"
  docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable; start Docker and try again"
  docker compose version >/dev/null 2>&1 || die "the Docker Compose plugin is missing (docker compose version)"
  local v major minor
  v="$(docker compose version --short 2>/dev/null | sed 's/^v//')"
  major="${v%%.*}"; minor="${v#*.}"; minor="${minor%%.*}"
  if [ "${major:-0}" -lt 2 ] || { [ "${major}" -eq 2 ] && [ "${minor:-0}" -lt 24 ]; }; then
    die "Docker Compose 2.24 or newer is required (found ${v})"
  fi
}

require_env_file() {
  [ -f "${CP_ENV_FILE}" ] || die "${CP_ENV_FILE} does not exist; run scripts/install.sh first"
}

# Refuse to run a stack whose env file still holds template placeholders.
require_no_placeholders() {
  local left
  left="$(sed -n 's/^[[:space:]]*\([A-Z0-9_]*\)[[:space:]]*=[[:space:]]*CHANGE_ME.*$/\1/p' "${CP_ENV_FILE}" | tr '\n' ' ')"
  [ -z "${left}" ] || die "${CP_ENV_FILE} still has CHANGE_ME placeholders for: ${left}- run scripts/install.sh, which generates them"
}

# True when the edge should terminate TLS itself: CP_SITE_ADDRESS names a host instead of a bare port.
tls_enabled() {
  local site
  site="$(env_value CP_SITE_ADDRESS)"
  case "${site}" in
    ""|:*|http://*) return 1 ;;
    *) return 0 ;;
  esac
}

# Docker Compose prefers a variable of the calling shell to the same key in the env file. A value left over in the
# shell (CP_EXTERNAL_ACTIONS from a test session, say) would be applied without a word, so it is named once -
# the name only, never the value. Variables these scripts set themselves are not listed.
_cp_overrides_shown=0
warn_shell_overrides() {
  [ "${_cp_overrides_shown}" = 0 ] || return 0
  _cp_overrides_shown=1
  [ -f "${CP_ENV_FILE}" ] || return 0
  local name names=""
  while IFS= read -r name; do
    case "${name}" in
      CP_ENV_FILE|CP_COMPOSE_PROJECT|CP_BACKUP_DIR|CP_BACKUP_PASSPHRASE|CP_BACKUP_UID|CP_BACKUP_GID) continue ;;
      CP_OWNER_EMAIL|CP_OWNER_NAME|CP_OWNER_PASSWORD) continue ;;
    esac
    # grep reads the files itself: in "cat | grep -q", grep leaves at the first match and pipefail can turn the
    # broken pipe of cat into "no match", which dropped names from this warning at random
    grep -qs "\${${name}[:}?-]" "${CP_COMPOSE_DIR}/compose.prod.yml" "${CP_COMPOSE_DIR}/compose.tls.yml" || continue
    [ "$(env_value "${name}")" = "${!name}" ] || names="${names}${names:+, }${name}"
  done < <(compgen -e | grep '^CP_' | sort)
  [ -z "${names}" ] || warn "set in this shell and different from the env file, so Docker Compose uses the shell's value: ${names}. Unset them to apply the env file."
}

compose() {
  warn_shell_overrides
  local files=(-f "${CP_COMPOSE_DIR}/compose.prod.yml")
  if tls_enabled; then files+=(-f "${CP_COMPOSE_DIR}/compose.tls.yml"); fi
  docker compose -p "${CP_COMPOSE_PROJECT}" --env-file "${CP_ENV_FILE}" "${files[@]}" "$@"
}

# URL the stack answers on from this machine.
local_url() {
  local bind host port
  if tls_enabled; then
    printf '%s' "$(env_value CP_PUBLIC_URL)"
    return
  fi
  bind="$(env_value CP_HTTP_BIND)"; bind="${bind:-127.0.0.1:4100}"
  host="${bind%:*}"; port="${bind##*:}"
  if [ "${host}" = "${bind}" ] || [ "${host}" = "0.0.0.0" ] || [ -z "${host}" ]; then host="127.0.0.1"; fi
  printf 'http://%s:%s' "${host}" "${port}"
}

http_status() {
  if command -v curl >/dev/null 2>&1; then
    curl -s -o /dev/null -m 8 -w '%{http_code}' "$1" 2>/dev/null || printf '000'
  elif command -v wget >/dev/null 2>&1; then
    if wget -q -T 8 -O /dev/null "$1" 2>/dev/null; then printf '200'; else printf '000'; fi
  else
    die "curl or wget is required to check health"
  fi
}

# Wait until the application reports ready through the reverse proxy.
wait_ready() {
  local timeout="${1:-900}" url waited=0 code
  url="$(local_url)/readyz"
  say "waiting for ${url} (up to ${timeout} s)"
  while [ "${waited}" -lt "${timeout}" ]; do
    code="$(http_status "${url}")"
    if [ "${code}" = "200" ]; then say "ready"; return 0; fi
    sleep 5; waited=$((waited + 5))
  done
  compose ps || true
  die "the application did not become ready in ${timeout} s; inspect: docker compose -p ${CP_COMPOSE_PROJECT} logs --tail 100 api migrate"
}

# Absolute backup directory, created if needed, exported for Compose (the ops service mounts it at /backups).
use_backup_dir() {
  local dir="${1:-${CP_BACKUP_DIR:-$(env_value CP_BACKUP_DIR)}}"
  dir="${dir:-${CP_ROOT}/backups}"
  case "${dir}" in /*|[A-Za-z]:*) ;; *) [ -n "${1:-}" ] || dir="${CP_ROOT}/${dir}" ;; esac  # env values are relative to the repository
  mkdir -p "${dir}"
  CP_BACKUP_DIR="$(cd "${dir}" && pwd)"
  export CP_BACKUP_DIR
  chmod 700 "${CP_BACKUP_DIR}" 2>/dev/null || true
  # On Linux the ops container runs as root: hand finished archives to the invoking user. Docker Desktop
  # (Windows, macOS) maps ownership itself, so nothing is set there.
  if [ "$(uname -s)" = "Linux" ]; then
    CP_BACKUP_UID="$(id -u)"; CP_BACKUP_GID="$(id -g)"
    export CP_BACKUP_UID CP_BACKUP_GID
  fi
}

# Ask for the archive passphrase without echo and export it for this process tree only.
ask_passphrase() {
  local again
  [ -t 0 ] || die "CP_BACKUP_PASSPHRASE is not set and there is no terminal to ask on"
  printf 'Archive passphrase (12+ characters, not shown): ' >&2
  IFS= read -r -s CP_BACKUP_PASSPHRASE; printf '\n' >&2
  if [ "${1:-}" = "confirm" ]; then
    printf 'Repeat the passphrase: ' >&2
    IFS= read -r -s again; printf '\n' >&2
    [ "${again}" = "${CP_BACKUP_PASSPHRASE}" ] || die "the passphrases do not match"
  fi
  [ "${#CP_BACKUP_PASSPHRASE}" -ge 12 ] || die "the passphrase must have at least 12 characters"
  export CP_BACKUP_PASSPHRASE
}
