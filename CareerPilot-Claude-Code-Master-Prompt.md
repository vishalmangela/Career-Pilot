# CareerPilot AI — Master Implementation Specification

> Source: specification supplied by the product owner on 2026-12-24. This file is the
> authoritative requirement text. Do not edit the requirement wording; record
> deviations in `DECISIONS.md` and status in `PROGRESS.md`.

Build CareerPilot AI in the current repository. Act as the responsible software architect, full-stack engineer, AI engineer, designer, tester and release engineer. Execute this entire specification as one project. Start coding during this session. Continue beyond planning, scaffolding and the first working workflow. Deliver a self-hosted web application, Windows companion and deployment package with a common identity, API, data model, policy engine and release process. No previous conversation or other prompt is required.

## 1. Execution loop and session recovery

Inspect repository instructions, git status, runtime, tools and existing code. Preserve unrelated work. In a new project initialize the repository structure below. In an existing project integrate compatible modules. Record deviations and reasons. Verify current official provider documentation before implementing integrations. Do not assume access to credentials, paid services or production infrastructure.

Create CLAUDE.md with concise resume instructions pointing to this specification and PROGRESS.md. Maintain REQUIREMENTS.md, ARCHITECTURE.md, IMPLEMENTATION_PLAN.md, TASKS.md, DECISIONS.md, TEST_RESULTS.md, BLOCKERS.md, SECURITY.md, DEPLOYMENT.md and CHANGELOG.md. Generate overlapping status views from a single tracked backlog. Map every requirement and test below to code, owner module, dependencies, evidence and status.

Repeat until all reachable tasks are verified:

1. Inspect actual repository and running services. Reproduce outstanding failures.
2. Choose the highest-priority unblocked requirement. Write acceptance criteria and a failing test where practical.
3. Implement migration, domain logic, API, worker, UI, authorization, audit and tests together where applicable.
4. Run migrations, build, start services, exercise real UI flows and inspect logs, network responses and generated files.
5. Diagnose failures, repair, retest affected cases and run regression tests. After five failed attempts change approach or record the reproducible blocker. Prevent unbounded loops.
6. Update evidence and checkpoint progress. Use PENDING, IN_PROGRESS, IMPLEMENTED, TESTED, VERIFIED, FAILED or BLOCKED. Continue independent work if credentials, hardware or permissions are unavailable.
7. At session restart, reread this file, project instructions and progress, verify current state and resume the first unfinished dependency. Never assume a background session will restart itself.

Build in dependency order. First prove one complete path from onboarding through verified facts, JD import, scoring, tailored PDF/DOCX, approved sandbox delivery, tracking, interview workspace, mock follow-up and feedback. Then finish connectors, automation, live assistance, desktop, analytics and release engineering. Keep every phase connected to the same application. No fake metrics, placeholder buttons, hardcoded success responses or production mocks.

## 2. Architecture and shared contracts

Use compatible stable releases, pin dependencies and commit lockfiles. Prefer a modular FastAPI backend and durable worker over unnecessary microservices.

* apps/web — Next.js, TypeScript, Tailwind, shadcn/ui, TanStack Query, React Hook Form, Zod, Recharts and React Flow.
* apps/desktop — Tauri Windows 11 companion sharing web components and typed API client. Keep macOS portable where feasible.
* services/api and services/worker — Python, FastAPI, Pydantic, async SQLAlchemy, Alembic and Temporal. Use LangGraph only for branching agent state that benefits from it. Temporal owns retries and durable scheduling.
* packages — AI gateway, agents, connectors, document engine, policies and shared contracts. Generate clients from OpenAPI. Use authenticated SSE or WebSockets for streaming.
* PostgreSQL with pgvector for records and retrieval, Redis for ephemeral cache, private filesystem or S3-compatible object storage for documents. Use python-docx, PyMuPDF, sandboxed LibreOffice and OCR.
* database/migrations, infrastructure/docker, infrastructure/kubernetes, infrastructure/helm, infrastructure/monitoring, tests, scripts and docs.

Create tenant-scoped migrations for accounts, memberships, preferences, verified career evidence, documents, embeddings, projects, job sources, employers, recruiters, jobs, JD revisions, requirements, matches, resumes, cover letters, applications, submission receipts, email threads, follow-ups, calendars, interviews, questions, feedback, providers, usage, agents, workflows, approvals, policy revisions, notifications, secret references and audit events. Enforce foreign keys, scoped uniqueness, indexes, retention and deletion.

Use application_id as the shared link across job, correspondence, resume and interview. Pin immutable JD, resume, questionnaire and cover letter revisions when submitting. A changed JD creates a diff and updates affected preparation without rewriting submitted history. Use a transactional outbox, idempotent consumers, correlation IDs and replay-safe handlers. Reconcile uncertain external results before retrying. Cancel scheduled actions when eligibility changes.

## 3. Universal model gateway and agents

Implement adapters for OpenAI, Anthropic, Gemini, Azure OpenAI, Bedrock, Vertex AI, DeepSeek, Mistral, Groq, OpenRouter, Cohere, Ollama, LM Studio, vLLM, Hugging Face, enterprise endpoints, OpenAI-compatible APIs and configurable REST mappings. Use LiteLLM or native SDKs where suitable. Provide an adapter SDK, example and contract suite for additional models. Expose generate, stream, structured output, embeddings, tool calls, model discovery, cost estimates and health checks. Negotiate capabilities and report unsupported operations clearly.

Build provider settings for endpoint, credential reference, auth type, region, model, deployment, API version, context, output limit, temperature, timeout, rate limits, prices, budgets, privacy, enablement, priority and connection tests. Route classification by cost, resume writing by quality, interview answers by latency and sensitive tasks by privacy. Support offline local models, local embeddings and local speech recognition. Enforce local-only mode at network boundaries. Never fail over beyond approved data destinations. Implement redaction, prompt versions, model comparison, usage reporting, quota reservations, timeouts, backoff, circuit breakers and cancellation.

Register these 30 responsibilities as composable, independently configurable capabilities:

* Career orchestration, profile extraction, job discovery, JD analysis, matching, resume writing, ATS validation, cover letters, applications and recruiter communication.
* Inbox classification, follow-ups, interview preparation, interview coaching, salary intelligence, skill gaps, employer research, career analytics, factual QA and policy enforcement.
* Interview context, question prediction, speech recognition, intent detection, answer generation, scenario retrieval, technical validation, session memory, performance evaluation and learning plans.

Give each an ID, description, typed inputs and outputs, permitted tools, provider selection, budget, timeout, retries, status, enable switch and redacted run history. Use deterministic checks for authorization, scoring and state changes. Parallelize independent retrieval. Avoid chains of 30 model calls. Agents cannot grant permissions or approve their own external actions.

## 4. Candidate memory and job search

Offer an optional editable onboarding draft for Vishal Mangela, Mumbai, B.Sc. IT, 17+ years of experience and approximately 10 years in leadership. Require verification before publication. Target Head, AVP, VP and Director roles in cloud operations, infrastructure, managed services, delivery, engineering, cloud practice, AIOps and digital transformation, also principal or enterprise cloud architect and suitable CIO/CTO opportunities. Include Mumbai, Navi Mumbai, Pune, Bengaluru, Hyderabad, remote India and configurable international roles.

Capture Azure, AWS, GCP, migration, security, ITSM, FinOps, Kubernetes, IaC, DevOps, resilience, governance, customer management, leadership, P&L and AI experience as candidate-editable topics. Import resumes, letters, certificates, education, projects, achievements, reviews, portfolio and profile exports from PDF, DOCX, TXT, CSV and approved images. Store fact ID, source, page, excerpt, confidence, date, confidentiality and approval. Flag conflicting dates, overlaps, expired credentials and inconsistent metrics. Support unverified, verified, conflicting, expired and rejected facts. Only verified, disclosure-approved facts may appear as personal claims. Never invent achievements, personal examples or compensation.

Build a capability matrix for LinkedIn, Naukri, Indeed, Foundit, Glassdoor, Cutshort, Hirist, Instahyre, Wellfound, Shine, TimesJobs, iimjobs, Google job sources, Microsoft, Amazon, Google Careers, Greenhouse, Lever, Workday, SmartRecruiters, SAP SuccessFactors, Oracle Recruiting and custom employer sites. Record allowed operations, documentation, auth, last sync, last error and live verification separately for discovery and candidate submission. Use authorized APIs, permitted feeds, job alert emails, pasted JDs, links and CSV/XLSX imports. Where direct access is unavailable, provide a prepared package, original link and manual confirmation. No unauthorized bots, scraping or bypasses of access controls, CAPTCHA or MFA.

Support incremental sync, pagination, expiry, source IDs, canonical URLs and similarity deduplication. Filter by role synonyms, employer, industry, geography, work mode, seniority, experience, salary, notice period, contract, posting age, skills, certifications, leadership, exclusions and prior applications.

Use configurable weights out of 100. Mandatory skills 25, experience 20, leadership 15, technical fit 15, industry 10, location 5, salary 5 and certifications 5. Show evidence, gaps, unknowns and separate hard eligibility gates. Report earned points and unknown weight. Unknown eligibility requires review. Default bands are 90+ highest, 80–89 strong, 70–79 review, 60–69 low, below 60 archive. Label this internal relevance, never hiring probability.

## 5. Resume studio and applications

Provide master variants for cloud operations head, VP managed services, IT infrastructure director, delivery head, enterprise architect, Azure architect, multi-cloud architect, IT operations head, cloud security leader, AI transformation, digital transformation, FinOps, executive and custom JD. Generate one-page, two-page and executive options. Link each claim to evidence. Match terminology accurately, prioritize relevant accomplishments, generate a personalized cover letter and show editable side-by-side diffs, versions, rollback and downloads.

Use single-column selectable text, standard headings, readable dates and contact details in body text. Ban hidden keywords, stuffing and invented qualifications. Measure requirement coverage, unsupported claims, grammar, readability, repetition, chronology and parsing. Re-extract DOCX and PDF, compare essential fields and reading order, inspect rendered pages and block broken exports. Use sanitized Candidate_Employer_Role_YYYYMMDD_vNN filenames. Never promise ATS selection.

Implement manual, approval-first default and explicitly enabled policy-based submission. Store reusable answers securely. Require review of unknown answers, sensitive declarations, work authorization ambiguity, compensation outside limits, legal commitments and independent assessments. Bind approval to exact recipient, action, files, content hash, policy revision and expiry. Invalidate after edits. Recheck before dispatch.

Track discovered, analyzed, shortlisted, resume generated, review, approved, submitting, uncertain, submitted, responded, screening, scheduled, interviewed, offer, rejected, withdrawn and closed. Require a receipt or explicit candidate confirmation for submitted. Enforce unique applications, concurrency locks and uncertain-result reconciliation.

## 6. Recruiter CRM, email and automation

Connect Outlook and Microsoft 365 via Graph, Gmail via OAuth and authorized SMTP/IMAP. Support inbox, drafts, sent history, threading, attachments, calendar invitations, interview reminders, bounces, opt-outs and suppression lists. Draft applications, introductions, referrals, confirmations, rescheduling, thank-you notes, follow-ups, salary discussions, offer clarification, joining dates and declines. Use authorized recruiting contacts. Validate recipient, employer, role and attachment before sending. Classify receipts, shortlists, interviews, assessments, document requests, rejections, offers and other replies. Route ambiguous matches for review. Stop follow-ups on reply, rejection, closure, opt-out, permanent bounce or limit.

Create plain-English and visual policy editors with typed JSON schema, triggers, conditions, branches, actions, schedule, timezone, approvals, retry limits, budgets, simulation, dry run, versions, rollback, history and emergency stop. Show affected records and external actions before activation. Default to approval for every email and submission. Separate permissions for each. Enforce limits server-side across concurrent workers.

Default discovery every four hours, Asia/Kolkata, postings up to seven days old, shortlist at 80, prioritize at 90, ten applications and ten outbound emails daily, follow-ups after five and ten business days from initial contact, maximum two. Test this editable instruction as a separate disabled preset:

“Every morning at 8 AM find Cloud Operations Head, Cloud Delivery Head and VP Cloud roles in Mumbai, Pune or remote India posted in the last seven days. For matches of at least 85%, prepare the resume, cover letter and email for my approval.”

## 7. Interview memory, preparation and answers

On job selection or matched invitation, create or reopen the application workspace. Use the pinned submitted documents when available. Label drafts clearly before submission. Include employer research with sources and dates, technology, industry, expectations, communications, round, schedule, approved projects, skill gaps and permitted history. Scope keyword and vector retrieval by tenant, user and application before ranking. Keep short-term session context distinct from approved long-term memory. Isolate caches and summaries. Cancel stale streams when switching jobs. Reindex affected content on updates and purge derived data on deletion.

Generate a configurable, progressively built library of 50 high-priority, 50 advanced technical, 30 scenario, 25 leadership, 20 behavioral, 20 troubleshooting, 15 executive and 10 HR questions. Deduplicate across categories. Show critical/high/medium/low priority, JD rationale, competency, concise and detailed answers, evidence, example, follow-ups, mistakes, keywords, references, uncertainty and practice status. Cover architecture, migrations, production incidents, RCA, security, HA/DR, RPO/RTO, FinOps, ITSM, SLA, leadership, vendors, escalation, delivery, P&L, governance, compliance, transformation, AIOps, negotiation and 30/60/90-day plans. Identify predictions as practice material.

Maintain a case library with problem, industry, constraints, architecture, role, investigation, root cause, technical and managerial actions, resolution, measurable impact, lessons, evidence and confidentiality. Retrieve the closest verified example. If none fits, label a hypothetical scenario explicitly and avoid first-person claims. Distinguish sourced general knowledge from candidate experience. Redact customer identities and internal details unless cleared.

Support typed or pasted questions, mock voice interviews and explicitly permitted live coaching. For Zoom, Teams, Meet, Webex and other platforms use authorized captions, transcripts or consented audio inputs where available. Show tested capability per platform. Offer manual entry as a fallback. Require permission for live assistance and processing other participants’ audio. Show active capture, immediate pause and stop. Default to no persistent audio or transcripts, including logs, caches and traces. Make encrypted history opt-in with expiry and deletion. Provide private preparation notes and a separate presentation view with preview and screen-sharing warnings. Do not implement covert assistance, hidden recording or capture bypasses. Never promise invisibility during screen sharing.

Support Whisper, faster-whisper, Azure Speech, Google Speech, AWS Transcribe, Deepgram and custom adapters. Include microphone selection, noise control, voice activity detection, speaker differentiation where supported, interim text, technical vocabulary correction and adaptive question boundaries. Handle English, Indian English, Hindi, Marathi and Hinglish with independently selectable answer language.

Detect implied, multi-part and previously unseen questions. Resolve “why?”, “what happened next?” and similar follow-ups against the current discussion. Preserve the architecture, constraints, choices, previous answers and open issues. Detect contradictions. Retrieve JD, submitted resume, verified cases and technical sources concurrently. Ask for clarification when necessary. Never fill missing personal evidence with guesses.

Stream three to five grounded talking points first, then an expanded explanation, relevant case and likely follow-ups. Keep the visible card focused on the newest question. Allow short answers of 30–40, 60–75 or 120–150 words, detailed answers of 150–250 words, STAR, practical case, technical deep dive, executive, architecture diagram and troubleshooting formats. Tailor engineer answers to execution, architect answers to trade-offs, delivery answers to customers and operations, VP/CIO answers to strategy, risk and financial impact.

Warm selected models, precompute embeddings, cache validated answers with revision keys and cancel superseded work. Measure p50/p95/p99 on documented hardware. Target partial transcript under 1 second from speech onset, detection under 1.5 seconds, first tokens under 2 seconds, concise answer under 4 seconds and expanded answer under 8 seconds from question end. Report misses and fallback behavior.

Provide a resizable desktop panel with current question, answer, keywords, case, previous turns, follow-ups, language, font, theme, shortcuts, clear, pause, regenerate, simplify, expand, connectivity, provider and latency. Mock mode supports interviewer seniority, timed rounds, probing follow-ups and scoring. Provide evidence-based feedback on correctness, relevance, clarity, duration, repetition, leadership, communication and missing topics. Generate weak-area drills, spaced repetition, daily practice and readiness reports. Never silently modify verified facts.

## 8. Product interface and operations

Build responsive, keyboard-accessible light and dark layouts with searchable tables, filters, loading, empty, failure and recovery states. Group navigation around dashboard, AI assistant, profile and evidence, discovery and saved jobs, resume and ATS studio, letters, applications, CRM and inbox, interview calendar and coach, salary and skills, agents, workflows, policies, providers, costs, integrations, reports, audit and settings.

Show live agent activity, current decisions with evidence, pending approvals, risks and upcoming interviews. Include Kanban and table tracking with detail timelines. Show funnel, trends by source, role and location, interviews, offers, rejections, response and conversion rates, resume performance, skill demand, provider costs and estimated time saved. Document denominators, sample sizes and estimation methods. Source salary data with currency and date. Export Excel, CSV and PDF. Use actual records only.

Enforce secure authentication, optional Microsoft/Google SSO, MFA, RBAC, session revocation, tenant checks, TLS, encrypted storage and backups, rotation, secret references, redaction, export and deletion. Validate uploads and outbound destinations, sandbox conversion, scan files, enforce quotas and protect against CSRF, XSS and SSRF. Treat documents, messages and tool results as untrusted. No instructions embedded in them may grant permissions, change facts, disclose secrets or trigger actions. Allow only typed, authorized tools. Never expose unrestricted shell, SQL or arbitrary network access to agents.

Provide non-root multi-stage images, persistent volumes, readiness, health checks, graceful shutdown, resource limits, migrations, backups, restore, rollback, alerts, structured logs, OpenTelemetry, Prometheus and Grafana. Supply Docker Compose development and production files, Helm charts, GitHub Actions builds, dependency and image scans, Windows installer build and release instructions. Include README, .env.example, Makefile, install/start/stop scripts for PowerShell and Bash plus backup, restore and upgrade scripts. Document Docker Desktop on Windows 11, Ubuntu, Azure VM, EC2, Compute Engine and Kubernetes. Test docker compose up -d --build on a clean supported host when available.

## 9. Mandatory acceptance suite

Use Pytest, Vitest, Playwright on our application, contract tests and load tests. Use synthetic candidates and isolated sandboxes. Disable real email, applications, commitments, public deployments and paid calls in automated tests. Label mock, sandbox and authorized live evidence separately. Implement each numbered test with assertions.

01 Parse resume and trace extracted facts to source pages.
02 Flag conflicting employment dates.
03 Reproduce JD scores including unknown and hard-gate cases.
04 Export five distinct role variants from one profile.
05 Reject unsupported personal claims.
06 Compare PDF and DOCX extraction and visual layout.
07 Exercise provider capabilities and configured connection checks.
08 Fail over only to permitted providers.
09 Prove local-only mode blocks cloud requests.
10 Deduplicate imported alerts and cross-postings.
11 Attach the correct employer-specific resume.
12 Block unapproved sends and invalidate edited approvals.
13 Submit through an authorized sandbox connector.
14 Prevent duplicate submission under concurrent workers.
15 Reconcile timeout without resubmitting blindly.
16 Classify replies, update status and cancel follow-ups.
17 Complete mock interview and produce coaching feedback.
18 Measure transcription and streaming latency.
19 Compile and simulate the 8 AM policy precisely.
20 Verify schedule, daily caps and emergency stop.
21 Deny cross-user and cross-tenant access.
22 Ignore malicious JD and email instructions.
23 Restore backup into a clean database and compare records.
24 Restart containers without losing data.
25 Exercise every major page in a real browser.
26 Verify controls, filters, downloads and exports.
27 Recover interrupted workflows without duplicate effects.
28 Verify clean installation and health checks.
29 Check logs, traces and frontend bundles for secrets.
30 Verify retention, export and account deletion.
31 Create the correct workspace on job selection.
32 Generate the configured question library with coverage checks.
33 Switch employers mid-stream without leaking previous context.
34 Detect questions from permitted audio fixtures.
35 Evaluate Indian English and technical vocabulary.
36 Handle multiple questions in one utterance.
37 Follow Azure HA through regional failure, replication, RPO/RTO and cost.
38 Retrieve an approved personal example with evidence.
39 Label a hypothetical HTTP 502 incident when evidence is absent.
40 Block invented personal achievements in spoken-answer drafts.
41 Compare concise, detailed and executive answer formats.
42 Measure transcription percentiles against named hardware.
43 Measure first token, summary and complete answer latency.
44 Simulate provider outage during a session.
45 Verify allowed local fallback and safe failure without it.
46 Complete a continuous 60-minute mock session and measure memory use.
47 Confirm pause stops input processing and pending streams.
48 Check zero transcript persistence with history disabled.
49 Generate a scored improvement report and practice plan.
50 Refresh changed JD topics while preserving submitted history.
51 Exclude confidential data from answers and provider payloads.
52 Verify the presentation view excludes private notes.
53 Test all desktop controls and shortcuts on a supported Windows host.
54 Recover network interruption without stale answers.
55 Run the complete flow from candidate onboarding through job selection, document generation, sandbox approval and submission, invitation, interview, follow-up question, performance report and next practice session. Verify the same application ID and document revisions throughout.

## 10. Completion and launch

Add regression tests for newly discovered failures. Report exact commands, results, skipped cases, evidence paths, connector capabilities, credential dependencies, known limitations, release risks and the next unblocked task. Include start, login bootstrap, verification, backup and rollback instructions. Never print secrets. Distinguish DEVELOPMENT_ONLY, FUNCTIONAL_LOCAL_BUILD, STAGING_READY, PRODUCTION_CANDIDATE and PRODUCTION_VERIFIED. Reserve production verification for evidenced operation in an authorized target environment with applicable integrations, recovery, security and performance checks passed. Never convert an untested integration into a passing result.

Begin now. Inspect the repository, establish the backlog and implement the first complete workflow. Continue through all remaining modules using the same execution loop.
