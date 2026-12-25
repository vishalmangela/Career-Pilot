# Google Compute Engine

A single Ubuntu VM running the Compose stack. Create the VM as below, then follow the [Ubuntu guide](ubuntu.md)
from "Install Docker Engine" onwards. Operations are in [DEPLOYMENT.md](../../DEPLOYMENT.md).

Status: not deployed to Google Cloud from this repository; the commands below were not run. Check them against
the current `gcloud` reference before use. No model provider, job feed, mail or speech integration has been
verified against a live service.

## Sizing

| Use | Machine type | Disk |
| --- | --- | --- |
| One user or a small team | `e2-standard-4` (4 vCPU, 16 GB); `t2a-standard-4` on ARM64 where available | 80 GB `pd-balanced` |
| Trying it out | `e2-standard-2` (8 GB; tight) | 40 GB `pd-balanced` |

## Create the VM

```bash
PROJECT=<your-project>; ZONE=asia-south1-a; REGION=asia-south1

gcloud compute addresses create careerpilot-ip --project "$PROJECT" --region "$REGION"

gcloud compute instances create careerpilot \
  --project "$PROJECT" --zone "$ZONE" \
  --machine-type e2-standard-4 \
  --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
  --boot-disk-size 80GB --boot-disk-type pd-balanced \
  --address careerpilot-ip \
  --tags careerpilot \
  --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring

gcloud compute firewall-rules create careerpilot-web --project "$PROJECT" \
  --direction INGRESS --allow tcp:80,tcp:443 --target-tags careerpilot --source-ranges 0.0.0.0/0
```

Use `ubuntu-2404-lts-arm64` with an ARM machine type. Do not create rules for 4190, 4191 or 4134. SSH through
`gcloud compute ssh careerpilot --zone "$ZONE"` (OS Login; IAP if the VM has no public SSH rule); tunnels for
Grafana and Prometheus:

```bash
gcloud compute ssh careerpilot --zone "$ZONE" -- -L 4191:127.0.0.1:4191 -L 4190:127.0.0.1:4190
```

Then continue with the [Ubuntu guide](ubuntu.md), with your DNS record pointing at the reserved address.

## TLS options

- **Certificates by the stack**: `CP_SITE_ADDRESS=cp.example.com`, `CP_PUBLIC_URL=https://cp.example.com`.
- **External Application Load Balancer with a Google-managed certificate**: backend on instance port 4100 with
  health check path `/healthz`; in `.env` set `CP_HTTP_BIND=0.0.0.0:4100`, `CP_COOKIE_SECURE=true`,
  `CP_PUBLIC_URL=https://...` and `CP_TRUSTED_PROXIES=130.211.0.0/22 35.191.0.0/16` (Google's load balancer and
  health check ranges); allow port 4100 from those ranges only. Raise the backend service timeout to at least
  960 seconds for live events (server-sent events).

## Google Cloud services worth using

- **Secret Manager** for the copy of `CP_MASTER_KEY` and the backup passphrase.
- **Cloud Storage** for off-host backups: a bucket with object versioning and a retention policy, and a
  dedicated service account on the VM with `roles/storage.objectCreator` on that bucket only (it can add
  archives but not delete them). After each backup: `gcloud storage cp backups/<archive> gs://<bucket>/careerpilot/`.
- **Persistent disk snapshots** (snapshot schedules) complement, but do not replace, the application backup:
  a snapshot of a running database disk is crash-consistent only.
- **Cloud SQL for PostgreSQL** supports the `vector` extension, but the Compose stack is built around its own
  database container; an external database is a Kubernetes-chart option (`postgres.enabled=false`) and untested.

## Limits of this layout

One VM is one failure domain. Recovery after losing it is: create a new VM, install, restore the latest
archive from Cloud Storage with the master key from Secret Manager.
