#!/usr/bin/env bash
# CareerPilot AI - upgrade the production stack to the version in this checkout (or the image tag in .env).
#
#   scripts/upgrade.sh [--skip-backup] [--yes]
#   scripts/upgrade.sh --rollback
#
# Upgrade
#   1. takes a backup first (database + documents); its path is printed - it is your way back;
#   2. keeps the images the containers are running from under the tag "rollback" (locally built images; this
#      works whether or not CP_VERSION was changed for the upgrade), or records the running version (registry);
#   3. builds the new images (CP_IMAGE_PREFIX without a registry) or pulls them (CP_IMAGE_PREFIX with a registry,
#      version = CP_VERSION in the env file);
#   4. re-creates the containers: the one-shot migration runs first, then the application starts;
#   5. waits until the application reports ready. If it does not, the script stops and prints how to roll back.
#
# Rollback (--rollback)
#   Puts the previous images back and restarts. Database migrations are NOT reversed by this. If the new version
#   changed the schema, also restore the backup taken in step 1:
#       scripts/restore.sh backups/<archive> --replace
#   That returns the database and documents to the moment before the upgrade; anything entered since is lost.
# shellcheck source=scripts/_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

skip_backup=0; yes=0; rollback=0
for arg in "$@"; do
  case "${arg}" in
    --skip-backup) skip_backup=1 ;;
    --yes) yes=1 ;;
    --rollback) rollback=1 ;;
    -h|--help) sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: ${arg}" ;;
  esac
done

require_docker
require_env_file
require_no_placeholders

prefix="$(env_value CP_IMAGE_PREFIX)"; prefix="${prefix:-careerpilot}"
version="$(env_value CP_VERSION)"; version="${version:-local}"
images=(api worker web converter ops)
state_dir="${CP_ROOT}/.cache/upgrade"
mkdir -p "${state_dir}"

from_registry() { case "${prefix}" in */*) return 0 ;; *) return 1 ;; esac; }

if [ "${rollback}" -eq 1 ]; then
  if from_registry; then
    previous="$(cat "${state_dir}/previous-version" 2>/dev/null || true)"
    [ -n "${previous}" ] || die "no previous version was recorded; set CP_VERSION in ${CP_ENV_FILE} to the version you want and run scripts/start.sh"
    die "registry images: set CP_VERSION=${previous} in ${CP_ENV_FILE}, then run scripts/start.sh (this script does not edit your env file)"
  fi
  for image in "${images[@]}"; do
    if docker image inspect "${prefix}-${image}:rollback" >/dev/null 2>&1; then
      docker tag "${prefix}-${image}:rollback" "${prefix}-${image}:${version}"
      say "restored ${prefix}-${image}:${version} from the rollback tag"
    else
      warn "${prefix}-${image}:rollback does not exist; leaving ${prefix}-${image}:${version} as it is"
    fi
  done
  compose up -d --no-build
  wait_ready 900
  say "previous images are running. If the upgrade had changed the database schema, restore the pre-upgrade backup: scripts/restore.sh <archive> --replace"
  exit 0
fi

if [ "${yes}" -ne 1 ] && [ -t 0 ]; then
  printf 'Upgrade project "%s" now? The application restarts. [y/N] ' "${CP_COMPOSE_PROJECT}"
  read -r answer
  case "${answer}" in y|Y|yes|YES) ;; *) die "not confirmed; nothing was changed" ;; esac
fi

if [ "${skip_backup}" -eq 1 ]; then
  warn "skipping the pre-upgrade backup (--skip-backup): there will be no way back if a migration goes wrong"
else
  say "taking the pre-upgrade backup"
  "$(dirname "${BASH_SOURCE[0]}")/backup.sh"
fi

if from_registry; then
  running="$(docker inspect --format '{{.Config.Image}}' "$(compose ps -q api 2>/dev/null | head -n 1)" 2>/dev/null || true)"
  if [ -n "${running}" ]; then printf '%s\n' "${running##*:}" > "${state_dir}/previous-version"; fi
  say "pulling ${prefix}-*:${version}"
  compose pull api worker web converter ops
else
  # What to keep is what runs now: the image each container was created from. The version in the env file may
  # already name the new release, so "${prefix}-<image>:${version}" is only the last fallback.
  running="$(docker inspect --format '{{.Config.Image}}' "$(compose ps -aq api 2>/dev/null | head -n 1 || true)" 2>/dev/null || true)"
  running_version="${running##*:}"
  for image in "${images[@]}"; do
    keep=""
    container="$(compose ps -aq "${image}" 2>/dev/null | head -n 1 || true)"
    if [ -n "${container}" ]; then keep="$(docker inspect --format '{{.Image}}' "${container}" 2>/dev/null || true)"; fi
    if [ -z "${keep}" ] && [ -n "${running_version}" ] && docker image inspect "${prefix}-${image}:${running_version}" >/dev/null 2>&1; then
      keep="${prefix}-${image}:${running_version}"
    fi
    if [ -z "${keep}" ] && docker image inspect "${prefix}-${image}:${version}" >/dev/null 2>&1; then
      keep="${prefix}-${image}:${version}"
    fi
    if [ -n "${keep}" ]; then
      docker tag "${keep}" "${prefix}-${image}:rollback"
    else
      warn "found no image of '${image}' to keep: a rollback will leave ${prefix}-${image} as the upgrade builds it"
    fi
  done
  say "building the new images"
  compose build --pull
  compose build ops
fi

say "re-creating the containers (migrations run first)"
if ! compose up -d; then
  die "the stack did not start. Roll back with: scripts/upgrade.sh --rollback   (and restore the pre-upgrade backup if a migration ran)"
fi
if ! (wait_ready 900); then
  die "the new version is not ready. Roll back with: scripts/upgrade.sh --rollback   (and restore the pre-upgrade backup if a migration ran)"
fi
compose ps
say "upgrade complete. Keep the pre-upgrade backup until you are satisfied with the new version."
