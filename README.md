# CareerPilot AI

A self-hosted workspace for one job seeker (or a small team supporting them): an evidence-backed career
profile, job intake and scoring, tailored resumes and letters, an application tracker with human approval before
anything is sent, a recruiter inbox and follow-ups, and interview preparation with a visible practice assistant.
One application, one database, one model gateway, one sign-in.

What it deliberately does not do:

- It does not scrape job boards, drive browsers as a bot, or work around CAPTCHA, MFA or access controls.
  Job postings come in through documented public feeds, files you import, or text you paste.
- It does not send e-mail or submit an application without a person approving that exact action.
- It never promises that a resume will be selected by an applicant tracking system or a recruiter. Scores are
  estimates with their reasons shown.
- It does not hide from screen sharing or recording and has no covert capture. Interview help is a visible window.
- It does not invent candidate facts. Generated text is tied to facts the candidate has verified.

## Status - read this first

- The current release stage (`DEVELOPMENT_ONLY`, `FUNCTIONAL_LOCAL_BUILD`, `STAGING_READY`,
  `PRODUCTION_CANDIDATE` or `PRODUCTION_VERIFIED`) and the next unblocked task are in [PROGRESS.md](PROGRESS.md).
- What was actually executed, with which kind of evidence (`mock`, `sandbox`, `local`, `live`), is in
  `tests/evidence/results.json`. A test counts only when it ran in this repository.
- **No model provider, speech engine, job feed, mail integration or single sign-on provider has been verified
  against a live service.** They are exercised against mocks and the project's own sandbox. Treat every
  integration as untested until you have verified it with your own account.
- External actions are **disabled** in a new production installation (`CP_EXTERNAL_ACTIONS=disabled`).
- The deployment package (images, Compose stack, scripts, Helm chart, workflows) has its own verification
  table in [DEPLOYMENT.md](DEPLOYMENT.md#verification-status-of-this-package). Do not assume a part works because
  it is in the repository.

## Run it on one machine

Requirements: Docker Desktop (Windows 11, macOS) or Docker Engine with the Compose plugin 2.24+ (Linux),
4 CPU cores and 8 GB of memory available to Docker, about 12 GB of disk for images. Images build for
x86-64 and ARM64.

Windows (PowerShell, in the repository folder):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Linux, macOS, WSL:

```bash
scripts/install.sh
```

The install script

1. creates `.env` from [.env.example](.env.example) and fills in generated secrets (master key, database, cache
   and Grafana passwords, a one-time bootstrap token) without printing them,
2. builds the images and starts the stack `careerpilot` (database migrations run before the application starts),
3. waits until the application reports ready.

Then open <http://127.0.0.1:4100>. The stack listens on this machine only until you configure a public
address and TLS ([DEPLOYMENT.md](DEPLOYMENT.md#address-and-tls)).

### Create the first account (login bootstrap)

Public registration is closed. While the installation has no user, the one-time token `CP_BOOTSTRAP_TOKEN`
authorises creating exactly one owner:

```powershell
scripts\bootstrap-owner.ps1
```

```bash
scripts/bootstrap-owner.sh
```

The script asks for the owner's e-mail address, name and a password of at least 12 characters and makes the
request from inside the API container, so neither the token nor the password appears on a command line. For an
unattended installation it reads the same three answers from standard input, one per line. Sign in
at the address above, turn on two-factor authentication, then remove `CP_BOOTSTRAP_TOKEN` from `.env`. Further
people are added by the owner (`POST /api/account/members`); they do not register themselves.

### Verify the installation

```bash
docker compose -p careerpilot ps                      # every service "running", health "healthy"
curl -fsS http://127.0.0.1:4100/healthz               # {"status":"ok","version":"..."} - the process is up
curl -fsS http://127.0.0.1:4100/readyz                # {"status":"ready","checks":{...}} - database reachable, schema
                                                      # present; "worker" names the engine of the background worker
```

Operator views, published on this machine only: Prometheus <http://127.0.0.1:4190>, Grafana
<http://127.0.0.1:4191> (user `admin`, password `CP_GRAFANA_ADMIN_PASSWORD` in `.env`).

The automated version of these checks, plus restart, backup/restore, upgrade/rollback and TLS checks, is the
acceptance module `tests/acceptance/test_operations.py` (tests 23, 24, 28 and five more). It builds and starts
its own throw-away stack named
`careerpilot-optest` and never touches another stack:

```bash
CP_RUN_DOCKER_TESTS=1 PYTHONUTF8=1 uv run pytest tests/acceptance/test_operations.py -q
```

### Start, stop

| | PowerShell | Bash |
| --- | --- | --- |
| Start (also after changing `.env`) | `scripts\start.ps1` | `scripts/start.sh` |
| Stop, keep containers and data | `scripts\stop.ps1` | `scripts/stop.sh` |
| Remove containers, keep data | `scripts\stop.ps1 -Down` | `scripts/stop.sh --down` |

Nothing in these scripts deletes a volume. `make help` lists the same commands for Linux and macOS.

### Back up and restore

```powershell
scripts\backup.ps1 -Encrypt              # asks for a passphrase; writes .\backups\careerpilot-backup-<time>.tar.enc
scripts\restore.ps1 backups\careerpilot-backup-<time>.tar.enc
```

```bash
scripts/backup.sh --encrypt
scripts/restore.sh backups/careerpilot-backup-<time>.tar.enc
```

A backup is one archive with the PostgreSQL dump, every stored document and a manifest with per-table and
per-file checksums; it can be taken while the application runs. A restore goes into a clean installation (empty
database, empty document store), checks the archive before changing anything and compares every table and file
with the manifest afterwards. `-Replace` / `--replace` drops the existing database first.

**The master key is not in the backup.** Copy `CP_MASTER_KEY` from `.env` to a safe place away from the
backups; a restored installation cannot read its documents without it. Details, scheduling and what is not
covered: [DEPLOYMENT.md](DEPLOYMENT.md#backup-and-restore).

### Upgrade and roll back

```powershell
git pull
scripts\upgrade.ps1            # backup -> keep current images as :rollback -> build -> migrate -> restart -> wait
scripts\upgrade.ps1 -Rollback  # put the previous images back
```

```bash
git pull && scripts/upgrade.sh
scripts/upgrade.sh --rollback
```

Rolling back the images does not reverse a database migration. If the new version changed the schema, also
restore the backup the upgrade took (`scripts/restore.* <archive> --replace`); everything entered after that
backup is lost. [DEPLOYMENT.md](DEPLOYMENT.md#upgrade-and-rollback) has the full procedure.

## Letting it act on the outside world

A new installation cannot send or fetch anything. Each of these is a separate, deliberate step by an
administrator, and none has been verified against a live service from this repository:

| Capability | Switch in `.env` | Also needed |
| --- | --- | --- |
| Hosted model providers | `CP_MODEL_CALLS=live` | a provider configured in the application with its own credential and an approved data destination |
| Local model server (Ollama, LM Studio, vLLM) | `CP_LOCAL_MODEL_HOSTS=host:port` | the server itself; works with `CP_MODEL_CALLS` left empty |
| Public job feeds (Greenhouse, Lever, SmartRecruiters) | `CP_JOB_FEEDS=live` | a feed configured per employer board |
| Sending e-mail, submitting applications | `CP_EXTERNAL_ACTIONS=live` | a connected mailbox or connector, and a human approval for every single send |
| Microsoft / Google sign-in | `CP_OIDC_*` | an app registration with the provider |

Submission to real job boards is manual: the application prepares the documents and answers, you submit them
on the employer's site and record the result. The only automated submission connector is the sandbox used in
tests. [docs/adapters.md](docs/adapters.md) explains how to add a provider, a speech engine or a feed and
which contract suites must pass first.

## Develop

Tests and the API run on the host virtual environment; only PostgreSQL and Redis come from Docker. The
commands, ports and machine-specific notes are in [CLAUDE.md](CLAUDE.md) and [PROGRESS.md](PROGRESS.md):

```bash
uv sync
docker compose -p careerpilot-dev -f infrastructure/docker/compose.dev.yml up -d postgres redis
PYTHONUTF8=1 uv run pytest -q          # refuses to run with CP_EXTERNAL_ACTIONS=live
```

Automated tests never send real e-mail, never submit a real application and never call a paid API.

## Layout

| Path | Contents |
| --- | --- |
| `apps/web` | Next.js user interface |
| `apps/desktop` | Tauri desktop companion (Windows installer built in CI) |
| `services/api` | FastAPI application (`cp_api`) |
| `services/worker` | background worker, Temporal or standalone (`cp_worker`) |
| `services/sandbox` | simulated job board, mail sink and provider simulators for tests only (`cp_sandbox`) |
| `packages/*` | contracts, policies, document engine, model gateway, agents, connectors |
| `database/migrations` | Alembic migrations |
| `infrastructure/docker` | Dockerfiles, `compose.dev.yml`, `compose.prod.yml`, `compose.tls.yml` |
| `infrastructure/kubernetes`, `infrastructure/helm` | plain manifests and a Helm chart |
| `infrastructure/monitoring` | Prometheus, alert rules, Grafana dashboard, OpenTelemetry collector |
| `scripts` | install, start, stop, backup, restore, upgrade (PowerShell and Bash) |
| `tests` | acceptance, unit, contract, load, end-to-end; evidence under `tests/evidence` |
| `docs` | deployment guides, adapter guide, research notes |

## Documentation

- [DEPLOYMENT.md](DEPLOYMENT.md) - operating the stack: configuration, TLS, backups, upgrades, monitoring,
  release procedure, known limitations.
- Platform guides: [Windows 11 with Docker Desktop](docs/deployment/windows-docker-desktop.md),
  [Ubuntu](docs/deployment/ubuntu.md), [Azure VM](docs/deployment/azure-vm.md),
  [AWS EC2](docs/deployment/aws-ec2.md), [Google Compute Engine](docs/deployment/gcp-compute-engine.md),
  [Kubernetes](docs/deployment/kubernetes.md).
- [docs/adapters.md](docs/adapters.md) - adding a model provider, a speech engine or a job feed.
- [.env.example](.env.example) - every setting, with placeholders only.

## Licence

[MIT](LICENSE).
