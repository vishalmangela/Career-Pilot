#!/usr/bin/env bash
# CareerPilot AI - back up the database and the document store into one archive.
#
#   scripts/backup.sh [--encrypt | --no-encrypt] [--out DIR] [--keep N] [--verify ARCHIVE]
#
#   --encrypt      encrypt the archive (AES-256-GCM, key derived from a passphrase with scrypt). The passphrase
#                  is read from CP_BACKUP_PASSPHRASE, or asked for without echo. It is never stored.
#   --no-encrypt   write a plain archive even when CP_BACKUP_PASSPHRASE is set
#   --out DIR      where the archive goes (default: ./backups, or CP_BACKUP_DIR)
#   --keep N       afterwards keep only the newest N archives in that directory
#   --verify FILE  check an existing archive against its manifest and exit
#
# The application keeps running: the dump and the per-table checksums in the manifest come from one database
# snapshot. The archive holds the PostgreSQL dump, every stored document (already encrypted at rest) and a
# manifest. It does NOT hold CP_MASTER_KEY; keep that somewhere else, or the documents in a restored
# installation cannot be read. Redis and Temporal history are not backed up (see DEPLOYMENT.md).
# shellcheck source=scripts/_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

mode=""; out=""; keep=""; verify=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --encrypt) mode="--encrypt" ;;
    --no-encrypt) mode="--no-encrypt" ;;
    --out) out="${2:?--out needs a directory}"; shift ;;
    --keep) keep="${2:?--keep needs a number}"; shift ;;
    --verify) verify="${2:?--verify needs an archive}"; shift ;;
    -h|--help) sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
  shift
done

require_docker
require_env_file

if [ -n "${verify}" ]; then
  [ -f "${verify}" ] || die "${verify} does not exist"
  use_backup_dir "$(dirname "${verify}")"
  case "${verify}" in *.enc) [ -n "${CP_BACKUP_PASSPHRASE:-}" ] || ask_passphrase ;; esac
  compose run --rm -T --no-deps ops /opt/ops/backup.py verify "/backups/$(basename "${verify}")"
  exit 0
fi

use_backup_dir "${out}"
if [ "${mode}" = "--encrypt" ] && [ -z "${CP_BACKUP_PASSPHRASE:-}" ]; then ask_passphrase confirm; fi
if [ "${mode}" = "--no-encrypt" ]; then unset CP_BACKUP_PASSPHRASE; fi

args=(/opt/ops/backup.py create --out-dir /backups --data-dir /data)
if [ -n "${mode}" ]; then args+=("${mode}"); fi
if [ -n "${keep}" ]; then args+=(--keep "${keep}"); fi

say "writing the backup to ${CP_BACKUP_DIR}"
compose run --rm -T ops "${args[@]}"
