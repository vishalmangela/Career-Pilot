# PROGRESS

Checkpoint file for session recovery. Updated by hand at every milestone; the per-requirement and
per-test status tables are generated into REQUIREMENTS.md / TEST_RESULTS.md from `backlog/backlog.yaml`
(not created yet — see "Not done yet").

Last updated: 2026-12-24 (session 1, after the first end-to-end path passed)

## Release stage

DEVELOPMENT_ONLY — one end-to-end test passes (sandbox evidence). The 55 numbered acceptance tests
are not written yet, there is no web UI, no desktop build and no deployment package.

## Verified by an actual run (see `tests/evidence/results.json`)

| Test | Evidence | Result |
| --- | --- | --- |
| `tests/acceptance/test_first_path.py::test_first_complete_path` | sandbox | passed (host run, 7.3 s) |

That test drives the public HTTP API only: register → upload synthetic resume → extracted facts start
unverified → candidate verifies → JD import from the sandbox ATS → 8-component score → application +
workspace → tailored resume (PDF and DOCX downloaded and checked) + cover letter + questionnaire →
submit refused without approval → approval → sandbox submission with receipt → status history →
workspace pinned to the submitted revisions → 220-question library with full coverage → mock interview
with a probing follow-up → scored feedback → practice items.

## Implemented (code exists; only the row above has test evidence)

- Workspace: uv workspace (Python 3.12), 9 members, `uv.lock`, dev compose (postgres+pgvector, redis).
- `cp_contracts`, `cp_policies` (scoring, automation schema, 8 AM compiler, approvals binding),
  `cp_docs` (parse, extract, claims, resume, render, ATS), `cp_connectors` (dedupe, importers,
  submission, mail), `cp_gateway.egress` (outbound guard only — no model adapters yet),
  `cp_agents` (safety, JD analysis, registry of 30 capabilities, e-mail writer and classifier,
  knowledge base, question bank, listening, answering, evaluation).
- API (`cp_api`, 126 OpenAPI paths): auth, profile/evidence, jobs, studio, applications/approvals/
  submissions, mail/CRM/follow-ups/calendar, interview workspace/library/sessions/streaming/mock/
  feedback/practice. Domain runtime: outbox dispatcher with idempotent consumers, scheduled maintenance.
- Migrations `0001` (schema) and `0002` (fix for the immutability trigger found by the first test run).
- Sandbox service (`cp_sandbox`): ATS + mail sink with fault injection.
- Test harness: `tests/conftest.py` (isolated `*_test` database, Redis db 1, own sandbox process on a
  free port, per-test tenants, evidence recorder), `tests/helpers.py`.

## Not done yet (in dependency order)

1. AI gateway adapters, routing, failover limits, quotas, usage, prompt versions, adapter SDK +
   contract suite; provider settings API. STT adapters.
2. Job-source capability matrix + permitted feeds (Greenhouse/Lever/SmartRecruiters), CSV/XLSX import route.
3. Automation: policies API (compile, simulate, dry run, versions, rollback, enable), scheduler,
   Temporal worker (`cp_worker`).
4. Account/settings/notifications/audit/privacy (export, deletion) API, analytics + exports, realtime.
5. Acceptance tests 01–55 (pytest), unit/contract/load tests.
6. Web UI (Next.js), generated TypeScript client, Vitest, Playwright; Tauri desktop project.
7. Infrastructure: converter container, production compose, Helm, monitoring, CI, scripts, docs.
8. `backlog/backlog.yaml` + `scripts/gen_docs.py` → REQUIREMENTS, ARCHITECTURE, IMPLEMENTATION_PLAN,
   TASKS, DECISIONS, TEST_RESULTS, BLOCKERS, SECURITY, DEPLOYMENT, CHANGELOG.

## Next

Step 1 above (gateway), then 2–4, then the numbered acceptance tests against everything that exists.

## Commands

```bash
# infrastructure (only ever the careerpilot-dev project)
docker compose -p careerpilot-dev -f infrastructure/docker/compose.dev.yml up -d postgres redis

# regression suite — runs on the HOST venv (see CLAUDE.md for why)
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q

# one test
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/acceptance/test_first_path.py -q

# development database migrations
PYTHONUTF8=1 .venv/Scripts/python.exe -m alembic upgrade head

# API on the host (sandbox on a second terminal)
PYTHONUTF8=1 .venv/Scripts/python.exe -m uvicorn cp_sandbox.app:app --port 4202
CP_SANDBOX_URL=http://127.0.0.1:4202 PYTHONUTF8=1 .venv/Scripts/python.exe -m uvicorn cp_api.main:app --port 4201
```

The test run creates/migrates `careerpilot_test`, truncates it, starts its own sandbox on a free
port and refuses to start when `CP_EXTERNAL_ACTIONS` is `live`.

## Known limitations found so far

- Host ports 4101/4102 are published by the `dev` container even when nothing listens inside it, so a
  host-run API/sandbox must use other ports (4201/4202 above) until the dev container is recreated.
- The LibreOffice converter container is not built yet: resume exports record `converter: unavailable`
  and rely on PyMuPDF re-extraction only.
- No model provider is called anywhere yet; all generation is deterministic.
