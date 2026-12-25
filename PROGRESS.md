# PROGRESS

Checkpoint file for session recovery. Hand-maintained. Per-requirement and per-test status tables are
generated (`python scripts/gen_docs.py`) into REQUIREMENTS.md / TASKS.md / TEST_RESULTS.md / BLOCKERS.md /
CHANGELOG.md from `backlog/backlog.yaml` and the recorded runs in `tests/evidence/`.

Last updated: 2026-12-25 06:50 IST (session 3)

## Release stage

**FUNCTIONAL_LOCAL_BUILD.** Every module is implemented, the full regression suite, the component tests and the
browser suite are green on this machine, and the packaged production stack was built, installed, restarted,
backed up and restored here. It is not STAGING_READY: nothing has run on a second machine, behind TLS, on
Linux, or against any live provider, mailbox, job feed, sign-in provider or speech engine.

## Latest full runs (all on this Windows 11 ARM64 machine)

| Suite | Result | Run id | Command |
| --- | --- | --- | --- |
| pytest (unit, contract, security, acceptance, load) | **189 passed, 1 skipped, exit 0**, 19 min 04 s | `20261225T004519Z-7f109c` | see "Commands", with `CP_RUN_DOCKER_TESTS=1` |
| Vitest (web components) | **105 passed, exit 0** | `vitest-20261225T011138Z-651b05` | `node tests/e2e/tools/evidence.mjs vitest` |
| Playwright (Microsoft Edge, production build of the web app) | **68 passed, 1 skipped, exit 0** | `playwright-20261225T010705Z-50cb7a` | `node tools/evidence.mjs playwright` in `tests/e2e` |

Skipped, with the recorded reason:

- `tests/contract/test_speech_adapters.py::test_in_process_whisper_reports_honestly_when_it_is_not_installed` -
  faster-whisper is not installed on this host, so in-process speech recognition was not exercised.
- Playwright "AT-53 native Tauri shell: packaged window, system-wide shortcuts and credential store" - the
  Rust/MSVC toolchain is not installed on this host (B-01).

## The 55 acceptance tests

54 VERIFIED (every linked automated test passed in the latest full run of its suite), 1 IMPLEMENTED:

- **AT-53** (desktop controls and shortcuts on a supported Windows host): the eight panel tests pass in a
  browser; the same panel inside the native window was never built or run, so the test is not claimed.

Requirements: 76 VERIFIED, 13 IMPLEMENTED (no linked test, or a linked test that is skipped), 1 BLOCKED
(R-2.3, the native companion). `REQUIREMENTS.md` has the list with the reason on every row.

Evidence labels in use: `mock`, `sandbox`, `local`. **No test carries `live`.**

## What "VERIFIED" does not mean here

- Tests 23, 24, 28, the converter half of 06 and the OCR test ran against the stack installed as Compose
  project `careerpilot-optest` on the development machine: linux/arm64 images, plain HTTP on loopback.
- Test 46 runs its sixty minutes on the session's reported clock unless `CP_SOAK_REAL=1`.
- Speech recognition evidence comes from the sandbox's simulated engines (B-04).
- The Bash operator scripts ran once through Git Bash on Windows (`tests/evidence/operations-bash.json`),
  never on Linux.

## Defects found by running the tests in this session (all fixed, each with a regression test)

Earlier in the session (acceptance suite): unknown eligibility scored as eligible (D-21), certifications and
degree missing from coverage (D-25), an invented award passing the claim checker (D-26), cross-tenant feedback
list returning 200, interview memory surviving account deletion, submitted applications following later resume
edits (D-23), rewritten manual-apply link (D-24), unknown reply kinds (D-22), unstable evidence order, a lost
plural in vocabulary correction, logging bound to the start-up stream, a 500 on case status change.

Review and browser suite: mail review queue, sign-in on every route, CSRF token no longer stored (D-31,
migration 0005), secrets masked in logs, commit before the response is sent, keep-alive ordering between the
edge and the API, unstable list order (D-37), separate limiter keys for exports.

First installation of the packaged stack:

- Docker Compose silently preferred `CP_*` variables of the calling shell to the env file; the stack ran with
  external actions in sandbox mode although its file said disabled. Operator scripts now name such variables (D-39).
- An image or scanned page that could not be read was stored as "read by OCR" with no text and no warning (D-41).
- The API logged nothing on a completed shutdown; `api.stop` is now its last line (D-40).

Final full runs:

- The practice list had lost the plan's weakest-first order once the record id became the tie-breaker; items
  now store their place in the plan (D-43, migration 0006, which also widens `practice_items.topic` to the 80
  characters the code stores).
- The sandbox's artificial delay could end one clock tick early on Windows (latency test 18 failed by 1.7 ms);
  test tooling only.

## Next (first unfinished item first)

1. Operator scripts that no test has run: `stop`, `upgrade` (and `--rollback`), `bootstrap-owner`, in both
   shells. Achievable on this machine: extend `tests/acceptance/test_operations.py`.
2. TLS overlay (`infrastructure/docker/compose.tls.yml`) has never been started.
3. Needs something this machine does not have (see BLOCKERS.md): native Tauri build (Rust + MSVC, B-01), any
   live integration (credentials and the owner's authorisation, B-02), real speech recognition (a model
   download or a cloud engine, B-04), Helm rendering / Linux / cloud targets (B-05).
4. Needs the owner's decision: pushing to GitHub. **Nothing is pushed.** The repository has no remote.

## Commands

```bash
# infrastructure (only ever the careerpilot-dev project)
docker start careerpilot-dev-postgres-1 careerpilot-dev-redis-1 careerpilot-dev-temporal-1

# full regression - HOST venv, one pytest session at a time, in the background, never piped into git.
# CP_RUN_DOCKER_TESTS=1 includes the five installed-stack tests (builds five images, starts fifteen containers
# as project careerpilot-optest, removes them afterwards); without it they are recorded as skipped.
: > .cache/tmp/failures.log
CP_RUN_DOCKER_TESTS=1 PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/unit tests/contract tests/security \
  tests/acceptance tests/load -q -p no:cacheprovider --durations=25 -rs > .cache/tmp/full.log 2>&1; echo "rc=$?" >> .cache/tmp/full.log

# failures are appended to .cache/tmp/failures.log as they happen; results merge into tests/evidence/results.json

# installed-stack tests alone; CP_OPTEST_SHELL=bash runs the Bash scripts (Git Bash on Windows),
# CP_OPTEST_KEEP=1 leaves the stack up, step logs are in .cache/optest/logs/
CP_RUN_DOCKER_TESTS=1 PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/acceptance/test_operations.py \
  -q -p no:cacheprovider -rs > .cache/tmp/ops.log 2>&1; echo "rc=$?" >> .cache/tmp/ops.log

# component tests
node tests/e2e/tools/evidence.mjs vitest

# browser suite: three servers, then the run (stop the servers afterwards)
PYTHONUTF8=1 .venv/Scripts/python.exe scripts/e2e_stack.py --reset up     # API 4201 + sandbox 4202, database careerpilot_e2e
(cd apps/web && npm run start)                                            # web 4100 (production build: npm run build first)
(cd apps/web && npm run desktop:preview)                                  # companion panel 4110
(cd tests/e2e && node tools/evidence.mjs playwright)
PYTHONUTF8=1 .venv/Scripts/python.exe scripts/e2e_stack.py down

# lint, API contract, status documents
.venv/Scripts/python.exe -m ruff check services packages tests scripts/gen_docs.py
PYTHONUTF8=1 .venv/Scripts/python.exe scripts/export_openapi.py --check
PYTHONUTF8=1 .venv/Scripts/python.exe scripts/gen_docs.py
```

Start, first-owner bootstrap, verification, backup, restore, upgrade and rollback for an installation are in
`README.md` ("Run it on one machine") and `DEPLOYMENT.md`.

## Known limits (details in BLOCKERS.md, DECISIONS.md, SECURITY.md, DEPLOYMENT.md)

- No integration is live-verified: model providers, Microsoft Graph, Gmail, SMTP/IMAP, Microsoft/Google
  sign-in, job feeds and speech engines were exercised only against the sandbox services in this repository.
- Not implemented: an S3 document store (documents live on a private volume); Claude on Bedrock / Vertex
  through the vendors' platform clients (the generic Bedrock and Vertex adapters exist); AWS Transcribe needs
  the `h2` package, which is not installed; there is no Alertmanager and no trace store.
- Never executed: the Helm chart and Kubernetes manifests, the GitHub Actions workflows (no remote), image and
  dependency scans, the Windows installer build, the Makefile, the TLS overlay, the `stop` / `upgrade` /
  `bootstrap-owner` scripts.
- Secret masking in logs works per process and tracks at most 4,096 values of 12 characters or more.
- DOCX page rendering and OCR exist only in the installed stack (LibreOffice in the converter image, Tesseract
  in the API image); the OCR evidence is clean synthetic text.
- Environment incidents this session: PostgreSQL crash recovery 2026-12-24 17:54-17:57 UTC; machine restart
  2026-12-25 01:04 IST.
