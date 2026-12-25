# Implementation plan

The build follows the dependency order of the specification: first one complete path through the product, then
breadth. Each phase ends with its acceptance tests; the current state of every requirement and test is generated
into `REQUIREMENTS.md`, `TASKS.md` and `TEST_RESULTS.md`, so this file describes the order and the reasons, not the
status.

## The loop used for every item

1. Inspect the repository and the running services; reproduce what is failing.
2. Pick the highest-priority unblocked requirement; write its acceptance criteria as a test.
3. Implement migration, domain logic, API, worker, UI, authorisation, audit and tests together.
4. Run migrations, build, start services, exercise the real flow, read logs and generated files.
5. Diagnose, repair, retest, then run the regression suite. After five failed attempts at one problem: change the
   approach or record a reproducible blocker in the backlog.
6. Record evidence (`tests/evidence/`), regenerate the status documents, commit a checkpoint.
7. On a new session: read the specification, `CLAUDE.md` and `PROGRESS.md`, verify the real state, resume the first
   unfinished dependency.

## Phases

| # | Phase | Depends on | Delivers | Acceptance tests |
|---|---|---|---|---|
| 0 | Foundation | - | Repository layout, pinned dependencies, compose development stack, configuration, schema and migrations, identity (sessions, CSRF, MFA, roles, tokens), audit chain, encryption and secret references, storage, error envelope, test harness with sandbox and evidence recorder | 21 (isolation), 30 (privacy) |
| 1 | First complete path | 0 | Resume import with page-traced facts, verification, JD import, scoring, tailored resume and letter in PDF and DOCX, approval-bound sandbox submission, tracking, workspace, mock follow-up, feedback - all on one application | 01-06, 11-13, 55 |
| 2 | Model gateway and agents | 0 | Provider adapters, contract suite and adapter SDK, routing, budgets, breakers, egress control and local-only mode, the 30 capabilities with run history, read-only assistant | 07-09, 22, 44, 45, 51 |
| 3 | Connectors and discovery | 1 | Capability matrix, feed adapters, importers (text, link, CSV/XLSX, alert e-mail), incremental sync, deduplication, filters | 10 |
| 4 | Reliability of external effects | 1 | Outbox and idempotent consumers, effect ledger, concurrency locks, reconciliation of uncertain results, Temporal worker and schedules | 14, 15, 27 |
| 5 | Recruiter CRM and mail | 1, 4 | Mail connectors, drafting for every kind, approval and sending, inbox sync, classification, follow-up rules, suppression, calendar and reminders | 16 |
| 6 | Automation policies | 4, 5 | Typed policy schema, plain-English compiler, simulation and dry run, versions and rollback, daily caps, emergency stop, the disabled 8 AM preset | 19, 20 |
| 7 | Interview preparation | 1, 2 | Workspace content, question library with coverage, case library with redaction, grounded answers in every format, follow-up resolution, JD refresh | 31-33, 37-41, 50, 52 |
| 8 | Live assistance and speech | 7 | Speech engine adapters, voice activity detection, vocabulary correction, question boundaries, consent and capture state, pause and stop, zero persistence by default, latency measurement | 18, 34-36, 42, 43, 47, 48, 54 |
| 9 | Mock interviews and coaching | 7 | Timed rounds, probing follow-ups, scoring, feedback report, drills, spaced practice, readiness | 17, 46, 49 |
| 10 | Analytics and reports | 1, 5 | Funnel, trends, rates, resume performance, skill demand, provider costs, time saved with documented denominators; CSV, Excel and PDF exports | 26 (exports) |
| 11 | Web application | 1-10 | Every navigation group, tables with search and filters, Kanban, approvals, policy editors, studio with diffs, interview coach and presentation view, light and dark themes, keyboard access | 25, 26, 29 (bundle), 52 (UI) |
| 12 | Windows companion | 11 | Tauri shell around the interview panel, shortcuts, always-visible capture state | 53 |
| 13 | Release engineering | 0-12 | Non-root images, production Compose, Helm chart, monitoring, CI with scans and installer build, install / start / stop / backup / restore / upgrade scripts, deployment documentation | 23, 24, 28 |
| 14 | Completion | all | Full regression run, generated status documents, final report with release stage, limitations and next task | all |

## Ordering rules

* A phase is not complete while its acceptance tests fail; later phases may start only on parts that do not depend
  on the failing behaviour.
* Work that needs credentials, hardware or permissions that are not available is recorded as a blocker with the
  exact step that fails, and independent work continues (`BLOCKERS.md`).
* Integrations are built against the provider's published documentation and exercised against the sandbox. They
  stay `sandbox` or `mock` evidence until an authorised live run exists.
* Every newly found defect gets a regression test before it is fixed.

## What "done" means for a release stage

| Stage | Meaning here |
|---|---|
| DEVELOPMENT_ONLY | Runs from source for its developers; parts of the suite fail or are missing. |
| FUNCTIONAL_LOCAL_BUILD | Every requirement that can be reached on a developer machine is implemented and its automated tests pass locally with sandbox evidence; installation from the package works on that machine. |
| STAGING_READY | As above, plus the production Compose or Helm deployment runs on a clean host with TLS, backups restore, and the browser and desktop suites pass against it. |
| PRODUCTION_CANDIDATE | As above, plus each integration that will be switched on has an authorised live verification, and load, recovery and security checks pass in staging. |
| PRODUCTION_VERIFIED | Evidenced operation in the authorised target environment with integrations, recovery, security and performance checks passed there. |

The current stage and the reasons for it are stated in `PROGRESS.md`.
