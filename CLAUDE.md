# CareerPilot AI — resume instructions

1. Read `CareerPilot-Claude-Code-Master-Prompt.md` (authoritative specification, do not edit its wording).
2. Read `PROGRESS.md` (current state, next unblocked task) and `BLOCKERS.md`.
3. Verify the real state before continuing: `git status`, `docker ps --filter name=careerpilot`,
   then run the regression suite (command in PROGRESS.md). Never trust a status line without re-running it.
4. Resume the first unfinished dependency listed under "Next" in PROGRESS.md.

## Rules that always apply

- Status vocabulary: PENDING, IN_PROGRESS, IMPLEMENTED, TESTED, VERIFIED, FAILED, BLOCKED.
  A test is only TESTED/VERIFIED when pytest/Vitest/Playwright actually ran it in this repository and the
  result file under `tests/evidence/` shows it. Never hand-edit a result to passing.
- Evidence labels are separate: `mock`, `sandbox`, `local`, `live`. No integration is "live verified"
  without an authorised run against the real service.
- Automated tests never send real e-mail, never submit real applications, never call paid APIs.
  `CP_EXTERNAL_ACTIONS` is `sandbox` (default) or `disabled` in every test environment.
- No fabricated candidate facts, metrics or successful integrations. No scraping, CAPTCHA/MFA bypass,
  covert capture or hidden recording features.
- Never print or commit secrets. `.env*`, `data/`, `backups/` are git-ignored.
- Status documents are generated: edit `backlog/backlog.yaml` (and `backlog/sections/*.md`), then run
  `python scripts/gen_docs.py`. Do not edit REQUIREMENTS/TASKS/TEST_RESULTS/BLOCKERS/CHANGELOG by hand.
- After five failed attempts at one problem: change approach or record a reproducible blocker.

## Environment facts (this machine)

- Windows 11 on ARM. Other projects' containers run on this host — only touch compose projects named
  `careerpilot*`. Host ports reserved for this project: 4100 web, 4101 api, 4102 sandbox, 4132 postgres,
  4179 redis, 4133/4134 temporal, 4190 prometheus, 4191 grafana.
- Tests and the API run on the **host venv**, not in the `dev` container. Measured 2026-12-24: importing
  the API takes ~4 s on the host and ~150 s in the container, because other projects' containers saturate
  the shared Docker VM's disk. Only PostgreSQL and Redis are used from the compose project (forwarded ports,
  ~30 ms per round trip). Host ports 4101/4102 are held by the `dev` container; use 4201/4202 on the host.
- The test session prepares its database through the forwarded port (migrations + one TRUNCATE); under load
  from other projects this alone takes 80–170 s and has exceeded 300 s. Run pytest in the background with
  output in `.cache/tmp/<name>.log` and a trailing `echo "rc=$?"`; never chain `git commit` after a pipe.
  pytest's per-test timeout is 600 s for that reason.
- Temporal: `docker compose -p careerpilot-dev -f infrastructure/docker/compose.dev.yml --profile temporal up -d temporal`
  (dev server, namespace `careerpilot`, gRPC 127.0.0.1:4133, UI 127.0.0.1:4134). Tests marked `temporal`
  skip with a recorded reason when it is not reachable.
- Host Python: `.venv/Scripts/python.exe` (uv, Python 3.12). `python` on PATH is the Store stub.
  Set `PYTHONUTF8=1` for console output. uv cache lives in `./.cache/uv` (C: is nearly full).
- Not installed on the host: MSVC build tools and Windows SDK, LibreOffice, Tesseract, make.
  The Tauri native build therefore stops at its first link step and is BLOCKED locally (B-01; CI builds it).
- Downloaded with the owner's permission into `.cache/tools/` (git-ignored, **not on PATH**; versions and
  checksums in PROGRESS.md): Helm (`.cache/tools/helm/<version>/windows-arm64/helm.exe`) and Rust (set
  `RUSTUP_HOME=D:/Jobs-Tool/.cache/tools/rust/rustup`, `CARGO_HOME=D:/Jobs-Tool/.cache/tools/rust/cargo`,
  `CARGO_TARGET_DIR=D:/Jobs-Tool/.cache/cargo-target`, and put `$CARGO_HOME/bin` on PATH for that command).
  kubectl ships with Docker Desktop. In Git Bash `link` is GNU coreutils, not a linker.
- Docker Desktop is shared with other projects' sessions, which may stop it for maintenance. If the engine is
  down, look at its log before starting it; never choose "Reset to factory defaults".

## Layout

`apps/web` Next.js UI · `apps/desktop` Tauri companion · `services/api` FastAPI (`cp_api`) ·
`services/worker` Temporal worker (`cp_worker`) · `services/sandbox` sandbox ATS + mail sink (`cp_sandbox`) ·
`packages/{contracts,policies,document_engine,ai_gateway,agents,connectors}` ·
`database/migrations` Alembic · `infrastructure/{docker,kubernetes,helm,monitoring}` ·
`tests/{acceptance,unit,contract,load,e2e,fixtures,evidence}` · `scripts` · `docs` · `backlog`.
