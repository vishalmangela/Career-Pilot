# Deploying and operating CareerPilot AI

This is the operator's guide for the packaged stack. Platform-specific steps are in `docs/deployment/`:
[Windows 11 with Docker Desktop](docs/deployment/windows-docker-desktop.md) ·
[Ubuntu](docs/deployment/ubuntu.md) · [Azure VM](docs/deployment/azure-vm.md) ·
[AWS EC2](docs/deployment/aws-ec2.md) · [Google Compute Engine](docs/deployment/gcp-compute-engine.md) ·
[Kubernetes](docs/deployment/kubernetes.md).

Two statements apply to everything below:

- **No adapter, job feed, mail integration, speech engine or single sign-on provider has been verified against a
  live service.** They pass contract tests against mocks and the project's sandbox only.
- The application never promises that an applicant tracking system or a recruiter will select a resume, and the
  interview assistant is a visible window: it does not hide from screen sharing or recording.

## Verification status of this package

Checked on a Windows 11 ARM64 development machine (Docker Desktop 29.10, Compose 5.8). Last updated 2026-12-25
after the first runs of the deployment tests. The recorded results are in `tests/evidence/results.json`.

| Part | Checked how | Not done |
| --- | --- | --- |
| `compose.prod.yml` | installed, started, restarted, removed and re-created as project `careerpilot-optest` by tests 28, 24 and 23: all fifteen services, health checks, non-root users, network isolation of the converter; memory and CPU limits, read-only root file systems, dropped capabilities and `no-new-privileges` read back from the runtime; every service ends by itself on the stop signal and the API and worker log a completed shutdown | arm64 only; plain HTTP on loopback only |
| `compose.tls.yml` | started by the start script for the site `localhost`: the proxy issues the certificate from its own local authority, and a test that trusts only that authority checks TLS 1.3, the certificate name, the HTTP redirect (308), `Secure` and `HttpOnly` cookies, HSTS and the cross-origin check on the HTTPS address | **issuance by a public certificate authority** (needs a public name and ports 80/443 reachable from the internet); HTTP/3 |
| `compose.dev.yml` | its PostgreSQL, Redis and Temporal are used by every test run | the `dev` container is not used for tests on this machine (see `CLAUDE.md`) |
| Dockerfiles (api, worker, web, converter, ops) | built from a clean project by the install script (first build and start 694 s, 80 s from cache); containers run as UIDs 10001 (api, worker), 10002 (converter), 1000 (web) | linux/arm64 only; no image scan ran locally |
| `scripts/backup.py`, `scripts/restore.py` | test 23: encrypted backup, verification, every volume destroyed, restore into a new empty database, 62 tables and the stored files compared row for row; wrong passphrase refused | restore into a different PostgreSQL major version not tried |
| `scripts/*.ps1` | every script is run against the stack by the regression run: `install`, `bootstrap-owner` (answers on standard input), `start`, `stop` and `stop -Down`, `backup` and `-Verify`, `restore`, `upgrade` and `upgrade -Rollback` | the interactive prompts (answers typed at a terminal); an upgrade that changes the database schema |
| `scripts/*.sh` | the same eight tests run once with the Bash scripts through Git Bash on Windows (`CP_OPTEST_SHELL=bash`, evidence in `tests/evidence/operations-bash.json`): all passed | **never run on Linux** (no Linux host here), which is where they are meant to run; ShellCheck not run |
| Kubernetes manifests | built with `kubectl kustomize` by a test; every reference between the objects is checked (selectors, Services, ports, probes, volumes, ConfigMap keys, network policy peers) and the result is compared with the rendered chart | **never applied**: there is no cluster, so no API server validated them and nothing was scheduled |
| Helm chart | `helm lint --strict` and `helm template` with Helm 3.22 and Helm 4.3 in five configurations by a test; the same reference checks; container commands compared with the Compose stack; a managed database or Redis without its address range is refused at render time | **never installed into a cluster**; a managed database or Redis was never connected |
| Prometheus rules, collector, Caddyfile, Grafana dashboard | loaded by the running services (test 28: 13 alert rules, scrape targets up, dashboard provisioned) and checked by each tool's own validator inside the stack: `promtool check config`, `promtool check rules`, `caddy validate`, `otelcol validate` for the running configuration and for the upstream variant | no alert was fired on purpose; no notification channel exists (no Alertmanager); the upstream variant never sent a span anywhere |
| GitHub Actions workflows | YAML parsed; every action pinned to a commit that was looked up | never executed (the project is on branch `dev` of the remote only; the workflows start from the default branch, a pull request or a tag) |
| `Makefile` | target list and tab indentation checked by script | **never executed** (`make` not installed) |
| Windows installer (Tauri) | the workflow is checked statically (both dependency sets installed from committed lockfiles, build with `--locked`); the Rust crates are locked and cargo confirms the lockfile; `cargo fmt --check` parses the Rust sources; a local `tauri build` built the panel and compiled the first 13 crates | **never linked, never run**: the local build stops at the first link step because the MSVC build tools and the Windows SDK are not installed (B-01). The Rust sources were never type-checked |
| Acceptance tests 23, 24, 28, the converter part of 06 (DOCX rendered by LibreOffice and compared with the PDF), image OCR (Tesseract in the API image), upgrade with rollback, the TLS overlay and the configuration validators | passed on this machine, see `TEST_RESULTS.md` | "clean" means a project with no containers, volumes or env file; the machine itself is the development machine and image layers came from its build cache after the first run |

The CI job `packaging` runs the validators that are unavailable locally (ShellCheck, `make --dry-run`) and
repeats `helm lint`, `helm template`, `kubectl kustomize`, `promtool`, `otelcol validate` and `caddy validate`.

Release stage: `FUNCTIONAL_LOCAL_BUILD`. `STAGING_READY` needs the installed-stack tests passing on a clean host
that is not the development machine, behind TLS with a certificate from a public authority; `PRODUCTION_CANDIDATE` and `PRODUCTION_VERIFIED` additionally need
the integrations you intend to use verified live, which this repository has not done for any of them.

## What gets deployed

```
                       host port (default 127.0.0.1:4100, or 80/443 with TLS)
                                        |
                                      edge  (Caddy)
                         /api, /healthz, /readyz |  everything else
                                 +---------------+---------------+
                                api                             web  (Next.js)
        +-----------+-----------+-----------+-----------+
     postgres     redis     converter   otel-collector   internet (only when you enable it)
   (pgvector)   (no disk)  (no network)        |
        |                                  prometheus -- grafana     (loopback ports 4190 / 4191)
     worker ---- temporal ---- temporal-postgres
```

| Service | Image | Role | Persistent data |
| --- | --- | --- | --- |
| `edge` | `caddy` | the only published application port; routes `/api/*`, `/healthz`, `/readyz` to the API and the rest to the UI; answers 404 for `/metrics` | `cp_edge_data` (certificates), `cp_edge_config` |
| `web` | `careerpilot-web` | Next.js UI, standalone build | none |
| `api` | `careerpilot-api` | FastAPI application | `cp_data` (documents) |
| `worker` | `careerpilot-worker` | delivers queued events, runs schedules and retention | `cp_data` |
| `migrate` | `careerpilot-api` | one-shot `alembic upgrade head`; API and worker wait for it | none |
| `converter` | `careerpilot-converter` | LibreOffice DOCX to PDF behind one HTTP endpoint | none |
| `postgres` | `pgvector/pgvector` (PostgreSQL 16) | application database | `cp_pg` |
| `redis` | `redis` | rate limits, short-lived state, live-event fan-out; no persistence by design | none |
| `temporal`, `temporal-postgres`, `temporal-schema`, `temporal-namespace` | `temporalio/server`, `postgres`, `temporalio/admin-tools` | workflow engine on its own PostgreSQL | `cp_temporal_pg` |
| `otel-collector`, `prometheus`, `grafana` | upstream images | traces, metrics, dashboards | `cp_prometheus`, `cp_grafana` |
| `ops` | `careerpilot-ops` | one-off backup / restore tool; never started by `up` | writes to the backup directory |

All third-party images are pinned by tag and digest in `compose.prod.yml`. The sandbox (simulated job board,
mail sink, provider simulators) is a test fixture and is not part of this stack.

### Isolation

- Our own images run as an unprivileged user (uid 10001 for api and worker, 10002 for the converter, `node` for
  the UI) with a read-only root file system, all Linux capabilities dropped and `no-new-privileges`.
- Networks: `app`, `data`, `convert`, `temporal` and `observe` are internal (no route out of the host). Only
  `edge`, and the API and worker through the `egress` network, can reach other machines.
- The converter is attached to `convert` only: it cannot reach the database, the cache or the internet. It has
  CPU, memory and process limits, a per-request time limit, and LibreOffice macros and Java are disabled.
- PostgreSQL, Redis, Temporal, the API and the UI publish no host port. Prometheus, Grafana and the optional
  Temporal UI are published on `127.0.0.1` only; reach them through an SSH tunnel or a VPN.
- The `ops` tool is the one exception to "non-root": it runs as root with only the capabilities needed to read
  the document volume and hand restored files back to the application user, has no listening port, and exists
  only for the duration of a backup or restore.

## Configuration and secrets

Everything is configured through one env file (`.env`, from [.env.example](.env.example), which documents every
setting). The install scripts create it with generated values and restrict its permissions. It is git-ignored;
never commit it.

- **`CP_MASTER_KEY`** (32 random bytes, base64) encrypts every stored document and credential. It is required in
  production, it is not included in backups, and there is no re-keying tool: losing it loses the documents, and
  changing it makes existing data unreadable. Keep a copy in a secret store that is not the backup location
  (Azure Key Vault, AWS Secrets Manager, Google Secret Manager, a password manager).
- Database, Redis, Temporal-database and Grafana passwords are generated per installation.
- Integration credentials (model providers, speech engines, mailbox OAuth client secrets) are not in `.env`.
  Store them in the application (encrypted under the master key), or as `CP_SECRET_*` variables in a second
  git-ignored file (`.env.secrets`), or as files in the data volume. Environment-backed secrets are bound to
  one account by name unless `CP_SECRET_ENV_SHARED=true` on a single-account installation.
- The backup passphrase is never stored by the scripts: export `CP_BACKUP_PASSPHRASE` in the shell that runs the
  backup, or let the script ask.
- **A variable set in the shell wins over the env file.** Docker Compose prefers a `CP_*` variable of the calling
  shell to the same key in `.env`, silently. The scripts therefore name (never print the value of) every such
  variable that differs from the env file before they call Compose. Run them from a shell without leftover
  `CP_*` variables; the first deployment test found a stack running with `CP_EXTERNAL_ACTIONS=sandbox` this way
  although its env file said `disabled`.

## Address and TLS

| Situation | Settings |
| --- | --- |
| Use on this machine only (default) | nothing: plain HTTP on `127.0.0.1:4100` |
| Public host, certificates handled by the stack | `CP_SITE_ADDRESS=cp.example.com`, `CP_PUBLIC_URL=https://cp.example.com`; DNS record pointing at the host; ports 80 and 443 open. The scripts add `compose.tls.yml`: Caddy obtains and renews a Let's Encrypt certificate, redirects HTTP to HTTPS, and the session cookie becomes HTTPS-only. |
| A private address on the local network | `CP_SITE_ADDRESS=192.168.1.20`, `CP_PUBLIC_URL=https://192.168.1.20`, `CP_COOKIE_SECURE=true`, `CP_HTTPS_BIND=192.168.1.20:443`. Caddy issues the certificate itself: the connection is encrypted, but browsers warn until its local authority is trusted. |
| TLS terminated in front (cloud load balancer, existing reverse proxy) | `CP_HTTP_BIND=0.0.0.0:4100` (or a private address), `CP_PUBLIC_URL=https://...`, `CP_COOKIE_SECURE=true`, `CP_TRUSTED_PROXIES=<the proxy's network>` so the client address in rate limits and the audit trail is the real one |

`CP_PUBLIC_URL` must equal the address in the browser exactly; sign-in callbacks and the cross-origin check
depend on it. Live events use server-sent events: a proxy in front must not buffer responses and should allow
requests of at least 16 minutes (`/api/events` and the interview answer stream). The API keeps an idle
connection for 75 seconds; a proxy or ingress that talks to it directly should close its own idle upstream
connections sooner (the bundled proxy does after 30 seconds), otherwise an occasional request is reset.

Do not publish the stack over plain HTTP on a public address: session cookies would travel unencrypted.

## Install, start, stop

| | PowerShell (Windows) | Bash (Linux, macOS, WSL) |
| --- | --- | --- |
| Install | `scripts\install.ps1` | `scripts/install.sh` |
| First owner | `scripts\bootstrap-owner.ps1` | `scripts/bootstrap-owner.sh` |
| Start / apply `.env` changes | `scripts\start.ps1` | `scripts/start.sh` |
| Stop | `scripts\stop.ps1` | `scripts/stop.sh` |
| Remove containers (data kept) | `scripts\stop.ps1 -Down` | `scripts/stop.sh --down` |

The scripts are thin wrappers around

```bash
docker compose -p careerpilot --env-file .env -f infrastructure/docker/compose.prod.yml [-f infrastructure/docker/compose.tls.yml] <command>
```

and address only the Compose project `careerpilot` (or `CP_COMPOSE_PROJECT`, which must start with
`careerpilot`). A different env file is selected with `CP_ENV_FILE`. No script removes a volume.

### First owner

Registration is closed (`CP_ALLOW_REGISTRATION=false`). `scripts/bootstrap-owner.*` creates the first owner with
the one-time `CP_BOOTSTRAP_TOKEN`; the token is refused as soon as one user exists. Remove it from `.env`
afterwards and run the start script. Owners add further members themselves.

### Health, readiness, shutdown

- `GET /healthz` - the API process answers. `GET /readyz` - the database is reachable and has a schema; the
  response also shows Redis and which engine the worker last reported (`temporal`, `standalone`, or `not_seen`).
- Every long-running container has a health check; `docker compose -p careerpilot ps` shows the result. The API
  becomes healthy only when `/readyz` passes, and the reverse proxy starts after it.
- On stop the API finishes in-flight requests for up to 25 s (stop grace 35 s) and the worker gets 40 s to
  finish running activities. Unfinished work is not lost: queued events stay in the database and are delivered
  after the restart.
- All services restart automatically (`unless-stopped`) after a crash or a reboot of the Docker daemon.

### Migrations

The `migrate` service runs `alembic upgrade head` on every `up`; the API and the worker start only after it
exits successfully, so they never run against a schema older than their code. A failed migration aborts the
start - read `docker compose -p careerpilot logs migrate`. Always take a backup before a version change (the
upgrade script does).

## Backup and restore

```bash
scripts/backup.sh --encrypt --keep 14                 # or: scripts\backup.ps1 -Encrypt -Keep 14
scripts/backup.sh --verify backups/<archive>          # read the whole archive and check it against its manifest
scripts/restore.sh backups/<archive>                  # into a clean installation
scripts/restore.sh backups/<archive> --replace        # DROP the existing database, clear the document store, restore
```

What an archive contains: `manifest.json` (format version, schema revision, per-table row counts and content
checksums, per-file sizes and SHA-256), the PostgreSQL dump (`pg_dump` custom format) and every file of the
document store. The dump and the table checksums come from one database snapshot, so a backup taken while the
application runs is consistent.

Encryption: with `--encrypt` (or whenever `CP_BACKUP_PASSPHRASE` is set) the archive is encrypted with AES-256-GCM
in authenticated chunks under a key derived from the passphrase with scrypt. A wrong passphrase, a truncated
file or a modified byte fails verification. Stored documents are already encrypted at rest under the master key;
the database dump is not, so unencrypted archives contain readable personal data - encrypt anything that leaves
the host.

What an archive does **not** contain:

- `CP_MASTER_KEY` (deliberately) and the env file. Keep them separately.
- Redis (rate-limit counters and transient state; rebuilt on start).
- Temporal workflow history. After a restore the worker starts new schedule workflows; events that were queued
  in the application database are delivered from there.
- Prometheus and Grafana data, and Caddy's certificates (re-issued automatically).

Restore rules: the archive is fully verified before anything changes; the target must be an empty database and
an empty document store unless `--replace` is given; afterwards every table and file is compared with the
manifest and the tool exits non-zero on any difference. The env file of the target installation must hold the
master key the backup was taken under.

Schedule it yourself - nothing schedules backups for you on a single host:

```cron
# /etc/cron.d/careerpilot  (Linux)  - 02:30 every night, keep 14, passphrase from a root-only file
30 2 * * * deploy cd /opt/careerpilot && CP_BACKUP_PASSPHRASE="$(cat /etc/careerpilot/backup-passphrase)" scripts/backup.sh --encrypt --keep 14 >> /var/log/careerpilot-backup.log 2>&1
```

On Windows use Task Scheduler ([guide](docs/deployment/windows-docker-desktop.md#scheduled-backups)); on
Kubernetes the chart installs a CronJob. Copy archives off the host, and rehearse a restore on another machine
before you rely on them. Acceptance test 23 is that rehearsal in automated form.

## Upgrade and rollback

```bash
git pull                       # or check out the release tag
scripts/upgrade.sh             # scripts\upgrade.ps1
```

1. A backup is taken first; its path is printed. Keep it until you are satisfied with the new version.
2. The images the containers are running from are kept as `careerpilot-<name>:rollback` (locally built images;
   it does not matter whether `CP_VERSION` was changed for the upgrade), or the running version is recorded
   (registry images, `CP_IMAGE_PREFIX` containing a registry).
3. New images are built from the checkout, or pulled at `CP_VERSION`.
4. Containers are re-created; `migrate` runs before the application starts.
5. The script waits for readiness and stops with instructions if it does not come.

Roll back:

```bash
scripts/upgrade.sh --rollback  # scripts\upgrade.ps1 -Rollback
```

puts the previous images back and restarts. **Migrations are not reversed by this.** If the upgrade changed the
schema, the old code may not run against the new schema; return the data to the pre-upgrade state as well:

```bash
scripts/restore.sh backups/<pre-upgrade archive> --replace
```

Everything entered after that backup is lost, so decide quickly after an upgrade whether to keep it. With
registry images the rollback is: set `CP_VERSION` back in `.env`, run the start script, and restore the backup if
a migration ran.

## Observability

- **Logs**: every service logs to stdout; the application writes structured JSON lines that carry a correlation
  id (also returned to the client in `X-Correlation-ID`). The API writes one line per request (method, route
  template, status, duration - never the path, query string, headers or body; health and metrics probes are not
  logged) and a line for each provider failure, policy block, external action, failed sign-in and unhandled
  error. Docker keeps 5 files of 20 MB per container
  (`docker compose -p careerpilot logs -f api`). Ship them with your host's log agent if you need retention.
- **Metrics**: the API exposes Prometheus metrics at `/metrics` inside the stack only. Recorded today:
  `cp_http_requests_total`, `cp_http_request_seconds`, `cp_agent_runs_total`, `cp_provider_calls_total`,
  `cp_provider_call_seconds`, `cp_external_actions_total`, `cp_policy_blocks_total`, `cp_outbox_pending`,
  `cp_answer_stage_seconds`, `cp_workflow_runs_total`. Prometheus also scrapes
  Temporal, the collector and itself.
- **Traces**: the API sends OpenTelemetry traces (OTLP/HTTP) to the collector, which derives request-rate and
  latency metrics from spans. To forward traces to your own backend set `CP_OTEL_CONFIG=collector-upstream.yaml`
  and `CP_OTEL_UPSTREAM_ENDPOINT`. Without that, traces are counted and dropped; there is no trace store in the
  stack.
- **Dashboard**: Grafana is provisioned with the "CareerPilot AI - overview" dashboard, which uses only the
  metrics listed above.
- **Alerts**: `infrastructure/monitoring/prometheus/alerts.yml` defines API down, metrics missing, Temporal down,
  collector down, server-error rate, slow requests, authentication-rejection spikes, failing or
  budget/credential-blocked providers, failing agent runs, external actions with an uncertain outcome or
  rejected, and policy-block spikes. **No Alertmanager is shipped**: the rules evaluate and show in Prometheus and
  Grafana, but nothing notifies anyone until you run an Alertmanager and uncomment the `alerting` block in
  `prometheus.yml`.

Known gaps: the worker has no metrics endpoint and does not emit traces, so there is no alert on queue backlog
or schedule failures (watch `worker` in `/readyz` and the worker's logs). `cp_outbox_pending` is set by the API's own background loop
only (`CP_INLINE_RUNTIME`); where the worker owns dispatch it stays at zero. `cp_answer_stage_seconds` and
`cp_workflow_runs_total` are recorded by the API process; the dashboard and the alert rules do not use these three yet.

## Resources

Default limits fit a host with 4 CPU cores and 8 GB of memory; each is a setting in `.env`
(`CP_API_MEMORY`, `CP_POSTGRES_MEMORY`, ...). Budget about 12 GB of disk for images, plus the database, the
document store (quota per user: `CP_USER_STORAGE_QUOTA_MB`), Prometheus retention (`CP_PROMETHEUS_RETENTION`,
default 15 days) and backups.

The stack is a single-host design. The API can run several replicas only on Kubernetes with a shared
(ReadWriteMany) document volume; that configuration has not been load-tested.

## Enabling integrations

`CP_EXTERNAL_ACTIONS=disabled` (the default) means: no e-mail is sent, no application is submitted, and - unless
overridden - no hosted model is called and no job feed is read. The switches are independent:

- `CP_MODEL_CALLS=live` - allow the hosted providers an administrator configures. `CP_LOCAL_MODEL_HOSTS` allows
  named local model servers without it. `CP_LOCAL_ONLY=true` forbids hosted providers regardless.
- `CP_JOB_FEEDS=live` - allow reading the public feed endpoints an administrator configures.
- `CP_EXTERNAL_ACTIONS=live` - allow sending through configured connectors. Every send still requires a human
  approval bound to the exact content, and the account's emergency stop (`POST /api/account/emergency-stop`)
  blocks all of it at once.

Before switching one on: configure the integration, run its connection test in the application, read
[docs/adapters.md](docs/adapters.md), and verify the behaviour with your own account. The repository contains no
evidence of a live run for any of them. Real job-board submission is manual by design.

## Before exposing an installation

- [ ] TLS is on, `CP_PUBLIC_URL` is the HTTPS address, `CP_COOKIE_SECURE=true`.
- [ ] The owner account uses two-factor authentication; `CP_BOOTSTRAP_TOKEN` has been removed from `.env`.
- [ ] `CP_ALLOW_REGISTRATION=false` unless you really want open sign-up.
- [ ] `CP_MASTER_KEY` is stored outside the host and outside the backups.
- [ ] Backups are scheduled, encrypted, copied off the host, and one restore has been rehearsed.
- [ ] Only ports 80/443 (and SSH from your own address) are reachable; 4190/4191 are not.
- [ ] `CP_TRUSTED_PROXIES` lists exactly the proxies in front of the stack, or is left at its default.
- [ ] The host receives security updates, and images are rebuilt regularly (base images are pinned, so they
      do not update by themselves).
- [ ] An Alertmanager or another notification path exists if you depend on the alerts.

## Continuous integration and releases

| Workflow | Runs on | Does |
| --- | --- | --- |
| `ci.yml` | push, pull request | `uv sync --frozen`, Ruff, pytest with PostgreSQL and Redis service containers and `CP_EXTERNAL_ACTIONS=sandbox`; web type check, Vitest and build; Playwright when specs exist; packaging validators; tests 23/24/28 on non-PR runs |
| `security.yml` | push, pull request, weekly | dependency review, `pip-audit`, `npm audit`, Trivy file-system scan (vulnerabilities, secrets, misconfiguration), Trivy scan of each built image, non-root check |
| `images.yml` | push, tags `v*` | builds all five images; on a tag pushes multi-architecture images to GHCR with provenance and SBOM and scans what was pushed |
| `desktop.yml` | changes under `apps/desktop`, manual | builds the Windows installer on `windows-latest` and uploads it with SHA-256 checksums |
| `release.yml` | tags `vX.Y.Z` | installer + packaged Helm chart attached to a **draft** GitHub release |

Every action is pinned to a full commit SHA. None of these workflows has run yet.

### Cutting a release

1. Make sure `main` is green in `ci.yml` and `security.yml`, and that `PROGRESS.md` states the release stage
   honestly.
2. Set the version: `version` and `appVersion` in `infrastructure/helm/careerpilot/Chart.yaml`, the image tags in
   `infrastructure/kubernetes/kustomization.yaml`, the package versions the project keeps in `pyproject.toml`,
   `apps/web/package.json` and the desktop project.
3. Tag and push: `git tag -s vX.Y.Z -m "CareerPilot AI vX.Y.Z" && git push origin vX.Y.Z`.
4. `images.yml` publishes `ghcr.io/<owner>/careerpilot-{api,worker,web,converter,ops}:X.Y.Z`; `release.yml`
   creates a draft release with the installer, `SHA256SUMS.txt` and the chart.
5. Install the tag on a clean host (or run acceptance tests 23, 24, 28 against it), then review and publish the
   draft. Deploy with `CP_IMAGE_PREFIX=ghcr.io/<owner>/careerpilot` and `CP_VERSION=X.Y.Z`.

### Windows installer

The desktop companion is a Tauri application. `desktop.yml` installs the Rust toolchain on a GitHub-hosted
Windows runner, runs `npm ci` in `apps/desktop` (the Tauri CLI) and in `apps/web` (the panel is built with the
web app's toolchain), checks the formatting of the Rust sources, then runs `npx tauri build -- --locked` - the
crates come from the committed `Cargo.lock` and a stale lockfile fails the build - and uploads the NSIS/MSI
bundle with checksums. To build locally you need Rust (stable, MSVC target), the Visual Studio C++ build tools
with a Windows SDK, and WebView2. On the machine this was written on Rust and WebView2 are present and the build
tools are not: the build stops at the first link step (`link.exe` not found, see B-01 in `BLOCKERS.md`), so the
installer has never been built.

The installer is **unsigned**: Windows SmartScreen warns on first run. Signing requires a code-signing
certificate the project does not have; until then, publish the checksums and tell users to verify them. The
companion is an ordinary visible window and must not be described as invisible to screen sharing.

## Known limitations and release risks

- The Compose package was built, installed, restarted, backed up and restored on one Windows 11 ARM64 machine
  only (see the table at the top). It has not run on Linux, on x86-64, behind TLS, or on Kubernetes.
- Single host, single database instance: no high availability, no point-in-time recovery. Recovery point is
  your last backup.
- No Alertmanager, no trace store, no worker metrics.
- `/metrics` on the API has no authentication; it is reachable only inside the stack (the reverse proxy and the
  Kubernetes ingress do not route it). Keep it that way.
- The web image bakes the API address in at build time (`CP_API_ORIGIN`, default `http://api:4101`); a different
  service name needs a rebuild.
- OCR runs inside the API container (Tesseract); a hostile image file is processed there, not in the converter
  sandbox. The converter also offers an OCR endpoint that the API does not use yet.
- Documents live on a file-system volume. Multiple API replicas on different nodes need a shared volume.
- No key rotation for `CP_MASTER_KEY`.
- Temporal history is not backed up; Temporal is used for scheduling and delivery, not as a system of record.
- Base images are pinned by digest. That makes builds reproducible and also means security fixes arrive only
  when someone updates the pins; `security.yml` reports what has become vulnerable.

## Troubleshooting

| Symptom | Look at |
| --- | --- |
| `set CP_... in the env file` on start | a required secret is missing from `.env`; run the install script, which generates it |
| API container restarts, log says the master key must decode to 32 bytes | `CP_MASTER_KEY` is not base64 of exactly 32 bytes |
| `/readyz` returns 503 with `schema: missing` | `docker compose -p careerpilot logs migrate` |
| Sign-in works but every change is refused with "cross-origin request refused" | `CP_PUBLIC_URL` differs from the address in the browser |
| You are signed out immediately over HTTP | `CP_COOKIE_SECURE=true` while using plain HTTP |
| Worker restarts every 30 s | Temporal is not reachable: `docker compose -p careerpilot logs temporal temporal-schema temporal-namespace` |
| PDF export reports the converter as unavailable | `docker compose -p careerpilot ps converter`, then its logs |
| Certificate not issued | DNS does not point at the host or ports 80/443 are closed: `docker compose -p careerpilot logs edge` |
| Restore refuses: "already holds tables" | the target is not clean; use `--replace` only if you mean to discard it |
| Backup archive verifies on the host but restore says wrong passphrase | `CP_BACKUP_PASSPHRASE` differs between the two shells |
