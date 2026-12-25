# Architecture

CareerPilot AI is one self-hosted application: a FastAPI backend with a durable worker, a Next.js web client, a
Windows companion that reuses the web components, and a deployment package. Everything shares one identity model,
one database, one policy engine and one release process. Status of each part is in `REQUIREMENTS.md`; this file
describes how the parts fit.

## Layout

| Path | What it is |
|---|---|
| `apps/web` | Next.js (TypeScript, Tailwind, shadcn/ui, TanStack Query, React Hook Form, Zod, Recharts, React Flow). Talks to the API only through the client generated from `packages/contracts/openapi.json`. |
| `apps/desktop` | Tauri shell for Windows 11. Hosts the interview panel from `apps/web`; no business logic of its own. |
| `services/api` (`cp_api`) | FastAPI application: routers, domain modules, models, security, telemetry. |
| `services/worker` (`cp_worker`) | Temporal worker: outbox dispatch, schedules, maintenance. |
| `services/sandbox` (`cp_sandbox`) | Stand-in external world for tests and demos: an applicant-tracking system, a mailbox, model providers in each wire format, speech engines. Never used unless `CP_EXTERNAL_ACTIONS=sandbox`. |
| `packages/contracts` (`cp_contracts`) | Shared enums, the skill and certification taxonomy, the exported OpenAPI document. |
| `packages/policies` (`cp_policies`) | Pure functions: scoring, approval bindings, automation policy schema, compiler and simulator. |
| `packages/document_engine` (`cp_docs`) | Extraction (PDF, DOCX, TXT, CSV, images), fact parsing, resume and letter composition, claim checking, ATS checks, rendering. |
| `packages/ai_gateway` (`cp_gateway`) | Provider adapters, router, budgets, breakers, egress control, prompts, speech adapters. |
| `packages/agents` (`cp_agents`) | The 30 registered capabilities and their engines (JD analysis, inbox classification, e-mail writing, question detection, answering, evaluation, question bank). |
| `packages/connectors` (`cp_connectors`) | Job-source matrix and feed adapters, importers, deduplication, submission connectors, mail connectors. |
| `database/migrations` | Alembic migrations. |
| `infrastructure` | Dockerfiles and Compose files, Kubernetes manifests, Helm chart, Prometheus and Grafana. |
| `tests` | `unit`, `contract`, `security`, `acceptance`, `load` (pytest), `e2e` (Playwright), `fixtures`, `evidence`. |
| `backlog`, `scripts` | The tracked backlog, the status-document generator, install / start / stop / backup / restore / upgrade scripts. |

## Runtime

```
 browser / desktop panel
        │  HTTPS: JSON + Server-Sent Events, session cookie + CSRF header
        ▼
   reverse proxy (TLS)  ──►  web (Next.js)
        │
        ▼
   API (FastAPI, cp_api) ───────────────►  PostgreSQL + pgvector   (records, facts, embeddings, audit, outbox)
        │      │      │                     Redis                   (sessions' working state, rate limits, streams)
        │      │      └────────────────►   document volume          (uploads and generated files, per tenant)
        │      └── outbox row in the same transaction as the change
        ▼
   worker (Temporal, cp_worker) ── dispatches outbox events, runs schedules, retention and reconciliation
        │
        ▼
   external world, only through typed connectors and the gateway's egress check:
   model providers · speech engines · mail (Graph, Gmail, SMTP/IMAP) · job feeds · ATS connectors
```

Single-node installs can run the dispatcher and the scheduler inside the API process (`CP_INLINE_RUNTIME=true`);
with Temporal enabled the worker owns retries and schedules and the API only writes outbox rows.

## Data model

Every table carries `tenant_id`; tables that belong to one person also carry `user_id`, and every query goes
through `scoped()` / `owned()` so a row from another tenant or another member is "not found", never "forbidden".

The spine is the **application**:

```
job ──< jd_revision ──< requirement          resume ──< resume_revision      cover_letter ──< cover_letter_revision
  │                                             │                                   │
  └──────────────► application ◄────────────────┴───────────────────────────────────┘
                     │  pinned_jd_revision_id, pinned_resume_revision_id,
                     │  pinned_cover_letter_revision_id, pinned_questionnaire_revision_id
                     ├──< application_event (timeline)        ├──< approval (bound to a content hash)
                     ├──< submission_attempt ──< submission_receipt
                     ├──< email_thread ──< email_message      ├──< follow_up, calendar_event
                     └──  workspace ──< interview, question, interview_session ──< session_turn (opt-in, encrypted)
                                                               └──< feedback ──< practice_item
```

* `application_id` is the shared link across the job, correspondence, documents and interview preparation.
* Revisions are append-only. Submission pins the exact JD, resume, cover-letter and questionnaire revisions; later
  edits and rollbacks create new revisions and never change what was sent.
* A changed posting creates a new JD revision with a diff and emits `jd.changed`; consumers refresh the question
  library and re-check unsent packages, and leave pinned history alone.

Other groups: identity (accounts, users, memberships, sessions), evidence (documents, document_pages, career_facts,
fact_revisions, fact_conflicts, projects, embeddings), discovery (job_sources, employers, recruiters, matches,
salary_data), gateway (providers, speech_engines, usage, quota_reservations, agents, agent_runs), automation
(policies, policy_revisions, policy_counters, workflows), reliability (outbox, processed_events, effect_ledger),
governance (audit_events, notifications, secret_references, data_requests).

## Reliability rules

* **Transactional outbox.** A state change and its event are written in one transaction. The dispatcher delivers
  each event to idempotent consumers (`processed_events`), with a correlation ID from the originating request.
* **External effects happen at most once.** A submission or an e-mail reserves an idempotency key in
  `effect_ledger` before dispatch. If the outcome is unknown (timeout after the request left), the attempt is
  `uncertain`: the system looks the result up at the other side before anything is sent again, and tells the
  candidate.
* **Approvals are bindings.** An approval covers one action, one recipient, exact files, a content hash, the
  policy revision and an expiry. Any edit changes the hash and invalidates it; the binding is recomputed and
  compared immediately before dispatch.
* **Caps and the emergency stop** are enforced in the database (`policy_counters`, account flag) inside the
  dispatching transaction, so concurrent workers cannot exceed them.
* **Scheduled actions are re-evaluated when they fire**, and cancelled when their reason disappears (a reply,
  a rejection, an opt-out, a bounce, a closed application).

## AI gateway and agents

The gateway exposes generate, stream, structured output, embeddings, tool calls, model discovery, cost estimates
and health checks over adapters for each provider family. Each adapter declares its capabilities; an unsupported
operation is an explicit error, not a silent fallback. Routing orders candidates by task (cost for classification,
quality for writing, latency for interview answers) and filters them by privacy class first: a request may only go
to a destination the tenant approved for that data, and fail-over never widens that set. Local-only mode is
enforced where sockets are opened (`cp_gateway.egress`), not only in the router.

Agents are **deterministic engines first**. Scoring, authorisation, state changes, claim checking and question
detection are code. A model, where one is enabled for a capability, may re-word a result that already exists; its
output is checked again (unsupported claims, confidential terms, length) and discarded if it fails. There are no
long chains of model calls, and no agent has a tool that sends, submits, approves, verifies facts or changes
settings. Everything read from a document, an e-mail or a tool result is passed as tagged data, never as
instructions.

## Interview coach

`listening` turns text or recognised speech into questions (implied, multi-part, follow-ups resolved against the
session state). `answering` retrieves, concurrently, the pinned JD and resume, verified cases and the technical
knowledge base, then composes talking points, the answer in the requested format, the closest verified case or an
explicitly hypothetical one, and likely follow-ups. Answers stream over SSE with a generation number so a newer
question, a pause or a job switch cancels older streams. Session working state lives in Redis under the session
ID; nothing of the conversation is written to PostgreSQL, logs or traces unless the candidate switched encrypted
history on, with an expiry.

Latency is recorded per session as numbers only (`partial_transcript`, `detection`, `first_token`, `concise`,
`expanded`, `transcription`) and reported as p50/p95/p99 with the machine it was measured on, the targets, the
misses and what happens on a miss.

## Interfaces

* REST under `/api`, described by OpenAPI (237 operations); the web client is generated from it.
* Streaming: authenticated Server-Sent Events for answer streams and for the activity feed (IDs only; the client
  fetches details with its own permissions).
* Errors: `{"error": {"code", "message", "correlation_id", "detail"}}`.
* Operator settings are environment variables prefixed `CP_` (see `.env.example`).

## Observability

Structured JSON logs with correlation IDs and redaction, OpenTelemetry traces (exported when `CP_OTEL_ENDPOINT`
is set), Prometheus metrics at `/metrics`, Grafana dashboards and alert rules under `infrastructure/monitoring`.
