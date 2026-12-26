# Kubernetes

Two equivalent packagings are provided: plain manifests with Kustomize (`infrastructure/kubernetes`) and a Helm
chart (`infrastructure/helm/careerpilot`). Use one of them, not both.

**Status - read before relying on this.** Neither packaging has been applied to a cluster. Both are built by
their own tools in the regression suite (`tests/unit/test_packaging_render.py`, skipped where a tool is absent):
the chart is linted with `helm lint --strict` and rendered by Helm 3 and Helm 4 in five configurations, the
manifests are built with `kubectl kustomize`, every reference between the resulting objects is checked
(selectors, Services, ports, probes, volumes, ConfigMap keys, network policy peers), the chart is compared with
the plain manifests, and its container commands with those of the Compose stack that the installed-stack tests
run. No API server has validated the objects (`kubectl apply --dry-run=server` needs a cluster), and nothing was
ever scheduled, so storage classes, the ingress controller, the network plugin and pod security admission are
untried: treat the first real installation as a test, on a non-production cluster. No model provider, job feed,
mail or speech integration has been verified against a live service.

## What is installed

| Workload | Kind | Notes |
| --- | --- | --- |
| api | Deployment + Service + HorizontalPodAutoscaler (1-4 replicas, CPU 70%) | waits for migrations in an init container; probes: `/healthz` (startup, liveness), `/readyz` (readiness) |
| worker | Deployment (1 replica, `Recreate`) | runs standalone by default; Temporal optional |
| web | Deployment + Service | Next.js UI |
| converter | Deployment + Service | no egress at all; only the API and the worker may call it |
| migrate | Job | `alembic upgrade head` |
| postgres | StatefulSet + Service + PVC | PostgreSQL 16 with pgvector, single instance (chart: optional) |
| redis | Deployment + Service | no persistence (chart: optional) |
| backup | CronJob + PVC | nightly (20:30 UTC) archive of database and documents, keeps 14 |
| Ingress | `/api` to api, everything else to web | `/metrics`, `/healthz` and `/readyz` of the API are not routed; check them with a port-forward |
| NetworkPolicies | default deny, then explicit allows | see "Network policy" |

Not installed: Temporal, Prometheus, Grafana, an OpenTelemetry collector, cert-manager, an ingress controller.
Use what your cluster already has; the chart can add a `ServiceMonitor` for the Prometheus Operator
(`metrics.serviceMonitor.enabled=true`), and `otel.endpoint` points the API at your collector.

## Prerequisites

- Kubernetes 1.27 or newer, `kubectl`, and Helm 3.12+ if you use the chart.
- An ingress controller (the manifests assume ingress-nginx; the annotations turn off response buffering and
  raise the read timeout for server-sent events) and a TLS certificate for the host (cert-manager, or a secret
  you create).
- **A CNI that enforces NetworkPolicy** (Calico, Cilium, Azure NPM, GKE Dataplane V2, ...). On a CNI that ignores
  NetworkPolicy the egress limits and the converter's isolation silently do not exist.
- A default StorageClass. The document volume is `ReadWriteOnce` by default; see "Scaling".
- metrics-server, for the autoscaler.
- The five images in a registry your cluster can pull from. The `images` workflow pushes
  `ghcr.io/<owner>/careerpilot-{api,worker,web,converter,ops}:<version>` on a version tag.

## Secrets

Create the Secret out of band; never commit real values.

```bash
kubectl create namespace careerpilot
kubectl -n careerpilot create secret generic careerpilot-secrets \
  --from-literal=master-key="$(openssl rand -base64 32)" \
  --from-literal=postgres-password="$(openssl rand -hex 24)" \
  --from-literal=redis-password="$(openssl rand -hex 24)" \
  --from-literal=bootstrap-token="$(openssl rand -hex 24)"
```

Store a copy of `master-key` outside the cluster: it encrypts every stored document, it is in no backup, and a
restored installation cannot read its documents without it. Add `backup-passphrase` (12+ characters) to have
the CronJob encrypt its archives. External Secrets or a CSI secret store can maintain the same Secret.

Integration credentials (provider keys, OAuth client secrets) go into a second, optional Secret whose keys
become environment variables of the API and worker only: `careerpilot-app-secrets` in the manifests,
`secrets.appSecrets` in the chart. Name the keys `CP_SECRET_T<account id>_...` as described in `.env.example`.

## Install with Helm

```bash
helm upgrade --install careerpilot infrastructure/helm/careerpilot \
  --namespace careerpilot \
  --set image.registry=ghcr.io/<owner> --set image.tag=<version> \
  --set publicUrl=https://cp.example.com --set ingress.host=cp.example.com
```

Review `values.yaml` first: ingress class and TLS secret, persistence sizes and storage classes,
`postgres.enabled` / `redis.enabled` (set to `false` and put the complete connection URLs into the Secret under
the keys `database-url` / `redis-url` to use managed services; while the network policies are on, also name the
address ranges they listen on in `externalDatabase.cidrs` / `externalRedis.cidrs` - the chart refuses to render
without them, because the pods could not reach the service. No managed service was ever connected in a test),
`networkPolicy.*` namespaces, `backup.*`. `externalActions` is `disabled` by default.
The chart's notes print the commands to wait for the migration Job and check readiness.

## Install with Kustomize

1. Edit `infrastructure/kubernetes/kustomization.yaml` (`images:` - your registry and version),
   `configmap.yaml` (`CP_PUBLIC_URL`, `CP_WEB_ORIGIN`) and `ingress.yaml` (host, TLS secret).
2. Create the Secret as above.
3. Apply and wait:

```bash
kubectl apply -k infrastructure/kubernetes
kubectl -n careerpilot wait --for=condition=complete job/careerpilot-migrate --timeout=10m
kubectl -n careerpilot rollout status deploy/careerpilot-api
```

A Job is immutable: before applying a new version, delete the finished migration job
(`kubectl -n careerpilot delete job careerpilot-migrate`) so it is created again with the new image. The Helm
chart avoids this by naming the Job after the release revision.

## First owner

Registration is closed; the bootstrap token authorises exactly one first account. Run the request from inside
an API pod so the token never appears on a command line:

```bash
kubectl -n careerpilot exec -it deploy/careerpilot-api -- python -c '
import getpass, json, os, urllib.request
body = {"email": input("Owner e-mail: "), "full_name": input("Full name: "),
        "password": getpass.getpass("Password (12+ characters): "), "bootstrap_token": os.environ["CP_BOOTSTRAP_TOKEN"]}
req = urllib.request.Request("http://127.0.0.1:4101/api/auth/register", data=json.dumps(body).encode(),
                             headers={"content-type": "application/json"}, method="POST")
print("created" if urllib.request.urlopen(req, timeout=60).status == 201 else "unexpected answer")'
```

Then remove `bootstrap-token` from the Secret and restart the API
(`kubectl -n careerpilot rollout restart deploy/careerpilot-api`).

## Verify

```bash
kubectl -n careerpilot get pods
kubectl -n careerpilot port-forward svc/careerpilot-api 4101:4101 &
curl -fsS http://127.0.0.1:4101/readyz                                  # {"status":"ready","checks":{...}}
curl -s -o /dev/null -w '%{http_code}\n' https://cp.example.com/api/auth/me   # 401: the API answers through the Ingress
curl -s -o /dev/null -w '%{http_code}\n' https://cp.example.com/login         # 200: the UI answers
```

`/readyz` shows `worker: standalone` (or `temporal`) once the worker has reported in, which takes up to a
minute.

## Network policy

Default deny for the namespace, then:

- ingress controller namespace -> api (4101) and web (4100); monitoring namespace -> api (4101, for `/metrics`);
- web -> api; api and worker -> postgres, redis, converter, DNS, and port 7233 in the Temporal namespace;
  api -> port 4318 in the monitoring namespace (traces);
- api and worker -> the internet on TCP 443, 465, 587 and 993 only, with private, link-local and metadata address
  ranges excluded;
- converter: no egress, not even DNS;
- backup and migration jobs -> postgres only.

Adjust the namespace names (`ingress-nginx`, `monitoring`, `temporal`) to your cluster. With a managed database
or Redis the chart replaces the rule for the in-cluster pod by one for the address ranges in
`externalDatabase.cidrs` / `externalRedis.cidrs`; the plain manifests have no such setting, so add that rule by
hand there. A local model server inside the cluster needs an explicit additional egress rule in both.

## Backup, restore, upgrade

- The CronJob runs the same `backup.py` as the scripts on a single host and writes to the `careerpilot-backups`
  volume. A volume in the same cluster is not an off-site backup: copy the archives out (a sidecar, a second
  CronJob, or your storage class's replication).
- Restore: `infrastructure/kubernetes/restore-job.example.yaml` documents the sequence - scale the API and
  worker to zero, run the Job against a clean database and an empty document store, read its report
  (`"ok": true`), scale back up.
- Upgrade: `helm upgrade` (or `kubectl apply -k` after changing the image tags). The migration Job runs first and
  the API's init container waits for it. Trigger a backup before upgrading:
  `kubectl -n careerpilot create job --from=cronjob/careerpilot-backup pre-upgrade-$(date +%s)`.
- Rollback: `helm rollback careerpilot <revision>` returns to the previous images. It does not reverse database
  migrations; if the upgrade changed the schema, also restore the pre-upgrade archive.

## Scaling

The document store is a file-system volume mounted by the API, the worker and the backup job.

- `ReadWriteOnce` (default): every pod that mounts it is kept on the same node by a pod-affinity rule, so the
  autoscaler adds API replicas on that one node only.
- `ReadWriteMany` (Azure Files, EFS, Filestore, CephFS): set `persistence.accessMode=ReadWriteMany`; replicas can
  spread across nodes.

Running more than one API replica has not been load-tested. Keep the worker at one replica.

## Temporal

By default the worker runs the same delivery and schedule loop without Temporal (`--standalone`). To use
Temporal, install it separately (its own Helm chart) and create the namespace `careerpilot` there. Chart: set
`temporal.enabled=true` and `temporal.address`. Manifests: set `CP_TEMPORAL_ENABLED: "true"` and
`CP_TEMPORAL_ADDRESS` in `configmap.yaml` and remove `--standalone` from the worker's arguments in `worker.yaml`.
The network policy already lets the API and the worker reach port 7233 in the namespace named `temporal`.
Temporal Cloud needs client certificates or an API key, which the worker does not configure today.
