# PROGRESS

Checkpoint file for session recovery. Hand-maintained. Per-requirement and per-test status tables are
generated (`python scripts/gen_docs.py`) into REQUIREMENTS.md / TASKS.md / TEST_RESULTS.md / BLOCKERS.md /
CHANGELOG.md from `backlog/backlog.yaml` and the recorded runs in `tests/evidence/`.

Last updated: 2026-12-25 10:30 IST (session 3)

## Release stage

**FUNCTIONAL_LOCAL_BUILD.** Every module is implemented, the full regression suite, the component tests and the
browser suite are green on this machine, and the packaged production stack was built, installed, restarted,
backed up, restored, upgraded, rolled back and served over TLS here. It is not STAGING_READY: nothing has run
on a second machine, on Linux, behind a certificate from a public authority, or against any live provider,
mailbox, job feed, sign-in provider or speech engine.

## Latest full runs (all on this Windows 11 ARM64 machine)

| Suite | Result | Run id | Command |
| --- | --- | --- | --- |
| pytest (unit, contract, security, acceptance, load) | **200 passed, 1 skipped, exit 0**, 16 min 18 s | `20261225T020242Z-f6df44` | see "Commands", with `CP_RUN_DOCKER_TESTS=1` |
| Vitest (web components) | **105 passed, exit 0** | `vitest-20261225T022044Z-35b41d` | `node tests/e2e/tools/evidence.mjs vitest` |
| Playwright (Microsoft Edge, production build of the web app) | **68 passed, 1 skipped, exit 0** | `playwright-20261225T022105Z-1db245` | `node tools/evidence.mjs playwright` in `tests/e2e` |

Skipped, with the recorded reason:

- `tests/contract/test_speech_adapters.py::test_in_process_whisper_reports_honestly_when_it_is_not_installed` -
  faster-whisper is not installed on this host, so in-process speech recognition was not exercised.
- Playwright "AT-53 native Tauri shell: packaged window, system-wide shortcuts and credential store" - the
  Rust/MSVC toolchain is not installed on this host (B-01).

Separate evidence, not part of the regression run: `tests/evidence/operations-bash.json` - the eight
installed-stack tests run once with the Bash operator scripts through Git Bash on Windows, 8 passed.

## The 55 acceptance tests

54 VERIFIED (every linked automated test passed in the latest full run of its suite), 1 IMPLEMENTED:

- **AT-53** (desktop controls and shortcuts on a supported Windows host): the eight panel tests pass in a
  browser; the same panel inside the native window was never built or run, so the test is not claimed.

Requirements: 84 VERIFIED, 5 IMPLEMENTED, 1 BLOCKED. `REQUIREMENTS.md` has the reason on every row:

- R-2.3 BLOCKED - the native companion (Rust and MSVC are not installed, B-01).
- R-3.6 - local speech recognition: the in-process engine is not installed (B-04).
- R-7.14 - the desktop panel is tested in a browser only (B-01).
- R-8.11 - Helm chart, workflows, scans and the installer build were never executed (B-05; see "Repository").
- R-8.13 - of the six platform guides only Windows 11 was followed end to end (B-05).
- R-10.2 - the completion report is a document; no automated test applies.

Evidence labels in use: `mock`, `sandbox`, `local`. **No test carries `live`.**

## What "VERIFIED" does not mean here

- It is a statement about automated tests in this repository, never about a real external service. Every
  model provider, mailbox, job source, sign-in provider and speech engine was exercised against the simulators
  and the sandbox service of this repository (labels `mock`, `sandbox`); none is live verified (B-02, B-04).
- The eight installed-stack tests (23, 24, 28, the converter half of 06, OCR, upgrade and rollback, the TLS
  overlay, the configuration validators) ran against the stack installed as Compose project
  `careerpilot-optest` on the development machine: linux/arm64 images, loopback only.
- TLS was exercised for the site `localhost` with the proxy's own local certificate authority. Issuance by a
  public authority was not.
- Upgrade and rollback were exercised for a version that does not change the database schema.
- Test 46 runs its sixty minutes on the session's reported clock unless `CP_SOAK_REAL=1`.
- The Bash operator scripts never ran on Linux.

## Defects found by running the tests in this session (all fixed, each with a regression test)

Acceptance suite: unknown eligibility scored as eligible (D-21), certifications and degree missing from
coverage (D-25), an invented award passing the claim checker (D-26), cross-tenant feedback list returning 200,
interview memory surviving account deletion, submitted applications following later resume edits (D-23),
rewritten manual-apply link (D-24), unknown reply kinds (D-22), unstable evidence order, a lost plural in
vocabulary correction, logging bound to the start-up stream, a 500 on case status change.

Review and browser suite: mail review queue, sign-in on every route, CSRF token no longer stored (D-31,
migration 0005), secrets masked in logs, commit before the response is sent, keep-alive ordering between the
edge and the API, unstable list order (D-37), separate limiter keys for exports.

First installation of the packaged stack:

- Docker Compose silently preferred `CP_*` variables of the calling shell to the env file; the stack ran with
  external actions in sandbox mode although its file said disabled. Operator scripts now name such variables (D-39).
- An image or scanned page that could not be read was stored as "read by OCR" with no text and no warning (D-41).
- The API logged nothing on a completed shutdown; `api.stop` is now its last line (D-40).

Full regression runs:

- The practice list had lost the plan's weakest-first order once the record id became the tie-breaker; items
  now store their place in the plan (D-43, migration 0006).
- The sandbox's artificial delay could end one clock tick early on Windows (latency test 18 failed by 1.7 ms);
  test tooling only.

Operator scripts and packaging (found by making tests run them):

- `upgrade` kept no rollback images when `CP_VERSION` was changed for the upgrade, so `--rollback` silently
  left the new version running. It now keeps the images the containers are running from (D-44).
- `bootstrap-owner` could not run without a terminal; it now reads its answers from standard input (D-45).
- The installer workflow ran `npm ci` in `apps/desktop` without a lockfile and never installed the web
  toolchain its build calls; it would have failed on its first run. The companion's CLI dependency was a range.
- The development Compose file used two images by floating tag; a development server's lock file was committed.
- The status generator never matched a requirement's link to a parametrised test, so R-3.1, R-3.2 and R-7.8
  stayed below TESTED whatever their tests did.

## Repository

- Remote `origin` (`git remote -v`) is the owner's private GitHub repository. On the owner's instruction the
  work was pushed on 2026-12-25 to a new branch `dev`, created there at commit `3e102d6`, without force. The
  local working branch is `dev` and tracks `origin/dev`; `git status -sb` shows whether anything is ahead.
- The remote's default branch `main` was not touched (D-50). It holds one commit made on GitHub - a one-line
  `README.md` - that shares no history with this project.
- No workflow is expected to have started: the push triggers name `main` and tags, no pull request exists,
  and manual and scheduled runs need the workflow files on the default branch. This was reasoned from the
  triggers in `.github/workflows/`; the repository's Actions page was not read.

## Next (first unfinished item first)

Nothing that this machine can do without a decision or a download is open. In order of usefulness:

1. **Owner's decision: bring the project onto the remote's default branch.** Until then no workflow can start
   (see "Repository"), and GitHub does not open a pull request between two branches that share no history.
   Two ways there, neither taken without the owner's word: merge the remote's one-commit `main` into `dev`
   (keeps both histories, needs no force) and open the pull request from `dev`; or make `dev` the default
   branch in the repository settings (manual and scheduled runs then work; the push triggers still name
   `main`). The first runs would be the first execution of: the operator scripts on Linux (`operations` job),
   `helm lint` / `helm template` / `kubectl kustomize` / ShellCheck / `make --dry-run` (`packaging`), image
   builds and scans, and the Windows installer build, which also writes the missing `Cargo.lock`.
2. **Owner's permission to download tools**: Rust and the MSVC build tools (B-01: native companion, AT-53,
   `Cargo.lock`), Helm (B-05: render the chart), a speech model (B-04).
3. **Credentials and authorisation** for any live check (B-02): a model provider key, a Microsoft or Google
   app registration, a mailbox. Each goes into the env file by the owner, never through a chat.
4. **A second machine**: a Linux host with a public name turns the installed-stack tests and the TLS overlay
   into STAGING_READY evidence.

## Commands

```bash
# infrastructure (only ever the careerpilot-dev project)
docker compose -p careerpilot-dev -f infrastructure/docker/compose.dev.yml up -d postgres redis
docker compose -p careerpilot-dev -f infrastructure/docker/compose.dev.yml --profile temporal up -d temporal

# full regression - HOST venv, one pytest session at a time, in the background, never piped into git.
# CP_RUN_DOCKER_TESTS=1 includes the eight installed-stack tests (builds five images, starts fifteen containers
# as project careerpilot-optest, removes them afterwards); without it they are recorded as skipped.
: > .cache/tmp/failures.log
CP_RUN_DOCKER_TESTS=1 PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/unit tests/contract tests/security \
  tests/acceptance tests/load -q -p no:cacheprovider --durations=25 -rs > .cache/tmp/full.log 2>&1; echo "rc=$?" >> .cache/tmp/full.log

# failures are appended to .cache/tmp/failures.log as they happen; results merge into tests/evidence/results.json.
# A partial run turns the tests it touches from VERIFIED into TESTED until the next full run.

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
`README.md` ("Run it on one machine") and `DEPLOYMENT.md`; each of those commands is run by a test.

## Known limits (details in BLOCKERS.md, DECISIONS.md, SECURITY.md, DEPLOYMENT.md)

- No integration is live-verified: model providers, Microsoft Graph, Gmail, SMTP/IMAP, Microsoft/Google
  sign-in, job feeds and speech engines were exercised only against the sandbox services in this repository.
- Not implemented: an S3 document store (documents live on a private volume); Claude on Bedrock / Vertex
  through the vendors' platform clients (the generic Bedrock and Vertex adapters exist); AWS Transcribe needs
  the `h2` package, which is not installed; there is no Alertmanager and no trace store.
- Never executed: the Helm chart and Kubernetes manifests, the GitHub Actions workflows (none has started, see
  "Repository"), image and dependency scans, the Windows installer build, the Makefile, ShellCheck.
- Not locked: the companion's Rust crates (`Cargo.lock` needs cargo).
- Not exercised: a certificate from a public authority; an upgrade that changes the database schema and the
  way back from it through the pre-upgrade backup; the scripts' interactive prompts.
- Secret masking in logs works per process and tracks at most 4,096 values of 12 characters or more.
- DOCX page rendering and OCR exist only in the installed stack (LibreOffice in the converter image, Tesseract
  in the API image); the OCR evidence is clean synthetic text.
- Environment incidents this session: PostgreSQL crash recovery 2026-12-24 17:54-17:57 UTC; machine restart
  2026-12-25 01:04 IST.
