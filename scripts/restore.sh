#!/usr/bin/env bash
# CareerPilot AI - restore a backup archive into a CLEAN installation and verify it.
#
#   scripts/restore.sh ARCHIVE [--replace] [--yes] [--no-start]
#
# What happens
#   1. the archive is read completely and checked against its manifest (an encrypted archive is authenticated
#      too); nothing is changed when it is damaged or the passphrase is wrong;
#   2. the application containers are stopped, the database server is started;
#   3. the database and the document store are restored. The target must be clean: an empty database and no
#      stored documents. With --replace the existing database is DROPPED and the document store is cleared
#      first - everything in this installation is replaced by the archive;
#   4. every table (row count and content checksum) and every file (SHA-256) is compared with the manifest;
#   5. the stack is started again (unless --no-start).
#
# CP_MASTER_KEY in the env file must be the key the backup was taken under; it is not in the archive.
# The passphrase of an encrypted archive is read from CP_BACKUP_PASSPHRASE or asked for without echo.
# shellcheck source=scripts/_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

archive=""; replace=0; yes=0; start=1
for arg in "$@"; do
  case "${arg}" in
    --replace) replace=1 ;;
    --yes) yes=1 ;;
    --no-start) start=0 ;;
    -h|--help) sed -n '2,18p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) die "unknown option: ${arg}" ;;
    *) [ -z "${archive}" ] || die "only one archive can be restored at a time"; archive="${arg}" ;;
  esac
done
[ -n "${archive}" ] || die "usage: scripts/restore.sh ARCHIVE [--replace] [--yes] [--no-start]"
[ -f "${archive}" ] || die "${archive} does not exist"

require_docker
require_env_file
use_backup_dir "$(dirname "${archive}")"
name="$(basename "${archive}")"
case "${name}" in *.enc) [ -n "${CP_BACKUP_PASSPHRASE:-}" ] || ask_passphrase ;; esac

say "checking ${name}"
compose run --rm -T --no-deps ops /opt/ops/restore.py "/backups/${name}" --verify-only

if [ "${yes}" -ne 1 ]; then
  [ -t 0 ] || die "refusing to restore without --yes when there is no terminal to confirm on"
  if [ "${replace}" -eq 1 ]; then
    printf 'This DROPS the database and clears the document store of project "%s", then restores %s.\nType the project name to continue: ' "${CP_COMPOSE_PROJECT}" "${name}"
    read -r answer
    [ "${answer}" = "${CP_COMPOSE_PROJECT}" ] || die "not confirmed; nothing was changed"
  else
    printf 'Restore %s into project "%s"? [y/N] ' "${name}" "${CP_COMPOSE_PROJECT}"
    read -r answer
    case "${answer}" in y|Y|yes|YES) ;; *) die "not confirmed; nothing was changed" ;; esac
  fi
fi

say "stopping the application containers"
compose stop edge web api worker >/dev/null 2>&1 || true
compose up -d --wait postgres

database="$(env_value CP_POSTGRES_DB)"; database="${database:-careerpilot}"
args=(/opt/ops/restore.py "/backups/${name}" --database "${database}" --create-database --data-dir /data)
if [ "${replace}" -eq 1 ]; then args+=(--replace); fi
compose run --rm -T ops "${args[@]}"

if [ "${start}" -eq 1 ]; then
  compose up -d
  wait_ready 900
else
  say "restored; not starting (--no-start). Start with: scripts/start.sh"
fi
