#!/usr/bin/env bash
# CareerPilot AI - create the first owner account of a new installation.
#
#   scripts/bootstrap-owner.sh                      asks for the answers
#   scripts/bootstrap-owner.sh < answers            unattended: three lines on standard input -
#                                                   e-mail address, full name, password
#
# Public registration is closed in production (CP_ALLOW_REGISTRATION=false). While the installation has no user,
# the one-time token CP_BOOTSTRAP_TOKEN authorises creating exactly one owner. This script asks for the owner's
# e-mail address, name and password (not shown, at least 12 characters) and makes that request from inside the
# API container, so neither the token nor the password leaves the machine or appears on a command line.
# Afterwards, add further people from the owner's account (POST /api/account/members) and remove
# CP_BOOTSTRAP_TOKEN from the env file; the token stops working as soon as the first user exists.
# shellcheck source=scripts/_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

case "${1:-}" in -h|--help) sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;; esac

require_docker
require_env_file
CP_OWNER_EMAIL=""; CP_OWNER_NAME=""; CP_OWNER_PASSWORD=""
if [ -t 0 ]; then
  printf 'Owner e-mail address: '; IFS= read -r CP_OWNER_EMAIL
  printf 'Full name: '; IFS= read -r CP_OWNER_NAME
  printf 'Password (12+ characters, not shown): '; IFS= read -r -s CP_OWNER_PASSWORD; printf '\n'
  printf 'Repeat the password: '; IFS= read -r -s again; printf '\n'
  [ "${again}" = "${CP_OWNER_PASSWORD}" ] || die "the passwords do not match"
else
  # unattended: the answers come from standard input and are read before anything else can consume it
  IFS= read -r CP_OWNER_EMAIL || true
  IFS= read -r CP_OWNER_NAME || true
  IFS= read -r CP_OWNER_PASSWORD || true
  CP_OWNER_EMAIL="${CP_OWNER_EMAIL%$'\r'}"; CP_OWNER_NAME="${CP_OWNER_NAME%$'\r'}"; CP_OWNER_PASSWORD="${CP_OWNER_PASSWORD%$'\r'}"
  if [ -z "${CP_OWNER_EMAIL}" ] || [ -z "${CP_OWNER_NAME}" ] || [ -z "${CP_OWNER_PASSWORD}" ]; then
    die "standard input must hold three lines: e-mail address, full name, password (or run this script in a terminal)"
  fi
fi
[ "${#CP_OWNER_PASSWORD}" -ge 12 ] || die "the password must have at least 12 characters"
[ -n "$(compose ps -q api 2>/dev/null </dev/null)" ] || die "the API container is not running; start the stack with scripts/start.sh"
export CP_OWNER_EMAIL CP_OWNER_NAME CP_OWNER_PASSWORD

compose exec -T -e CP_OWNER_EMAIL -e CP_OWNER_NAME -e CP_OWNER_PASSWORD api python -c '
import json, os, sys, urllib.error, urllib.request
token = os.environ.get("CP_BOOTSTRAP_TOKEN", "")
if not token:
    sys.exit("CP_BOOTSTRAP_TOKEN is not set for the API container; set it in the env file and run scripts/start.sh")
body = {"email": os.environ["CP_OWNER_EMAIL"], "full_name": os.environ["CP_OWNER_NAME"],
        "password": os.environ["CP_OWNER_PASSWORD"], "bootstrap_token": token}
req = urllib.request.Request("http://127.0.0.1:4101/api/auth/register", data=json.dumps(body).encode(),
                             headers={"content-type": "application/json"}, method="POST")
try:
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.load(r)
    print("owner account created for", out["user"]["email"], "- account:", out["account"]["name"])
except urllib.error.HTTPError as e:
    try:
        detail = json.load(e).get("error", {})
    except Exception:
        detail = {}
    sys.exit("the API refused the request (HTTP %s): %s" % (e.code, detail.get("message", "no detail")))
' </dev/null
unset CP_OWNER_PASSWORD
say "Sign in at $(local_url). Enabling two-factor authentication for this account is recommended."
