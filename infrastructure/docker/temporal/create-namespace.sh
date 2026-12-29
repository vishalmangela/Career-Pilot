#!/bin/sh
# Waits for the Temporal frontend and creates the CareerPilot namespace if it does not exist yet.
# Runs once per start as a one-shot container (temporalio/admin-tools). Idempotent.
set -eu

NAMESPACE="${DEFAULT_NAMESPACE:-careerpilot}"
ADDRESS="${TEMPORAL_ADDRESS:-temporal:7233}"
RETENTION="${NAMESPACE_RETENTION:-7d}"
MAX_ATTEMPTS="${TEMPORAL_HEALTH_CHECK_MAX_ATTEMPTS:-60}"
SLEEP_SECONDS="${TEMPORAL_HEALTH_CHECK_SLEEP_SECONDS:-5}"

attempt=1
until temporal operator cluster health --address "${ADDRESS}" >/dev/null 2>&1; do
  if [ "${attempt}" -ge "${MAX_ATTEMPTS}" ]; then
    echo "Temporal at ${ADDRESS} did not become healthy after ${MAX_ATTEMPTS} attempts" >&2
    exit 1
  fi
  echo "Temporal is not ready yet (attempt ${attempt}/${MAX_ATTEMPTS})"
  attempt=$((attempt + 1))
  sleep "${SLEEP_SECONDS}"
done

attempt=1
while :; do
  if temporal operator namespace describe -n "${NAMESPACE}" --address "${ADDRESS}" >/dev/null 2>&1; then
    echo "namespace '${NAMESPACE}' exists"
    exit 0
  fi
  if temporal operator namespace create -n "${NAMESPACE}" --retention "${RETENTION}" --address "${ADDRESS}" >/dev/null 2>&1; then
    echo "namespace '${NAMESPACE}' created (retention ${RETENTION})"
    exit 0
  fi
  if [ "${attempt}" -ge "${MAX_ATTEMPTS}" ]; then
    echo "could not create namespace '${NAMESPACE}' after ${MAX_ATTEMPTS} attempts" >&2
    exit 1
  fi
  attempt=$((attempt + 1))
  sleep "${SLEEP_SECONDS}"
done
