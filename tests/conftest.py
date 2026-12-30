"""Test harness.

Safety rules enforced before anything is imported:
* ``CP_EXTERNAL_ACTIONS`` is ``sandbox`` or ``disabled`` - a run with ``live`` aborts;
* an isolated database (``*_test``) and Redis database are used, never the development ones;
* the only external endpoints are the local sandbox ATS / mail sink started here.

Every test that carries ``@pytest.mark.acceptance(n)`` is recorded in ``tests/evidence/results.json``
with its outcome and evidence label, written by pytest itself from the real run.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import itertools
import json
import os
import platform
import re
import secrets
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "tests" / "evidence"

# ----------------------------------------------------------------------------- environment (before app import)

_mode = os.environ.setdefault("CP_EXTERNAL_ACTIONS", "sandbox")
if _mode not in ("sandbox", "disabled"):
    raise SystemExit(f"refusing to run tests with CP_EXTERNAL_ACTIONS={_mode!r}: tests never perform live external actions")

_DEV_DB = os.environ.get("CP_DATABASE_URL", "postgresql+asyncpg://careerpilot:careerpilot-dev-only@127.0.0.1:4132/careerpilot")
TEST_DB_URL = os.environ.get("CP_TEST_DATABASE_URL") or re.sub(r"/([^/?]+)(\?.*)?$", lambda mo: f"/{mo.group(1)}_test{mo.group(2) or ''}", _DEV_DB)
if not re.search(r"_test(\?|$)", TEST_DB_URL):
    raise SystemExit("the test database name must end in _test")
_redis = os.environ.get("CP_TEST_REDIS_URL") or re.sub(r"/\d+$", "", os.environ.get("CP_REDIS_URL", "redis://127.0.0.1:4179/0")) + "/1"
def _free_port() -> int:
    with contextlib.closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# A sandbox the caller already runs (CP_TEST_SANDBOX_URL) is reused; otherwise one is started on a free local port.
SANDBOX_URL = os.environ.get("CP_TEST_SANDBOX_URL") or f"http://127.0.0.1:{_free_port()}"
DATA_DIR = ROOT / ".cache" / "test-data"

os.environ.update({
    "CP_ENV": "test", "CP_DATABASE_URL": TEST_DB_URL, "CP_REDIS_URL": _redis, "CP_SANDBOX_URL": SANDBOX_URL,
    "CP_DATA_DIR": str(DATA_DIR), "CP_INLINE_RUNTIME": "false", "CP_TEMPORAL_ENABLED": "false", "CP_LOG_LEVEL": "INFO",
    "CP_MASTER_KEY": os.environ.get("CP_TEST_MASTER_KEY") or base64.b64encode(hashlib.sha256(b"careerpilot-test-only").digest()).decode(),
    "CP_PUBLIC_URL": "http://testserver", "CP_COOKIE_SECURE": "false", "CP_OTEL_ENDPOINT": "",
    "CP_MODEL_CALLS": "", "CP_JOB_FEEDS": "",  # empty: both follow CP_EXTERNAL_ACTIONS, whatever the shell exports
})
for _p in (ROOT, *(ROOT / "packages").glob("*"), *(ROOT / "services").glob("*")):
    if str(_p) not in sys.path and _p.is_dir():
        sys.path.append(str(_p))

from cp_api.config import Settings  # noqa: E402

Settings.model_config["env_file"] = None  # .env configures the installed application, never a test

RUN_ID = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
FAILURES = ROOT / ".cache" / "tmp" / "failures.log"
_results: dict[str, dict[str, Any]] = {}


# ----------------------------------------------------------------------------- evidence recorder


def pytest_configure(config: pytest.Config) -> None:
    EVIDENCE.mkdir(parents=True, exist_ok=True)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Iterator[None]:
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        acc = item.get_closest_marker("acceptance")
        ev = item.get_closest_marker("evidence")
        rec = _results.setdefault(item.nodeid, {"nodeid": item.nodeid, "acceptance": acc.args[0] if acc and acc.args else None,
                                                "evidence": ev.args[0] if ev and ev.args else "local", "duration_s": 0.0})
        rec["outcome"] = rep.outcome if rep.when == "call" else ("skipped" if rep.outcome == "skipped" else "error")
        rec["duration_s"] = round(rec["duration_s"] + rep.duration, 3)
        if rep.outcome == "skipped":
            rec["reason"] = str(rep.longrepr[2] if isinstance(rep.longrepr, tuple) else rep.longrepr)[:400]
        elif rep.outcome == "failed":
            rec["reason"] = str(rep.longreprtext)[-1500:]
        notes = getattr(item, "_evidence_notes", None)
        if notes:
            rec["notes"] = notes
        if rep.outcome == "failed":
            # written at once: a session that dies before its summary must not lose what failed and why
            with contextlib.suppress(OSError), FAILURES.open("a", encoding="utf-8") as fh:
                fh.write(f"\n===== {RUN_ID} {item.nodeid} ({rep.when})\n{rep.longreprtext}\n")
        if rep.when == "call" or rep.outcome != "passed":
            with contextlib.suppress(OSError, ValueError):
                _store_results()


def _git_revision() -> str:
    """The commit the run started from, with ``+changes`` when the working tree differed from it."""
    import subprocess

    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=20).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True,
                               timeout=30).stdout.strip()
        return (head or "unknown") + ("+changes" if dirty else "")
    except Exception:  # noqa: BLE001 - evidence is still written without it
        return "unknown"


def _read_results(path: Path) -> dict[str, Any]:
    """The recorded evidence. A file that cannot be read is set aside, never silently replaced by an empty one."""
    if not path.exists():
        return {"tests": {}, "runs": []}
    for _ in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.2)  # another writer may be replacing it this instant
    aside = path.with_name(f"results.unreadable-{RUN_ID}.json")
    with contextlib.suppress(OSError):
        os.replace(path, aside)
    return {"tests": {}, "runs": []}


def _store_results() -> tuple[dict[str, Any], dict[str, int]]:
    """Merge this session's results into results.json. Called after every test, so an aborted session keeps them."""
    path = EVIDENCE / "results.json"
    data = _read_results(path)
    counts: dict[str, int] = {}
    for rec in _results.values():
        counts[rec["outcome"]] = counts.get(rec["outcome"], 0) + 1
        rec.setdefault("at", datetime.now(UTC).isoformat(timespec="seconds"))
        data["tests"][rec["nodeid"]] = {**rec, "run_id": RUN_ID}
    tmp = path.with_name(f"results.{os.getpid()}.tmp")  # per process: two sessions never share a half-written file
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    return data, counts


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _results:
        return
    path = EVIDENCE / "results.json"
    data, counts = _store_results()
    args = [str(a) for a in session.config.invocation_params.args]
    paths = [a for a in args if a.startswith("tests")]
    # "full": whole directories were collected and at least the acceptance suite was among them (the regression run)
    scope = "full" if paths and all("::" not in a and not a.endswith(".py") for a in paths) and any(
        a.rstrip("/") in ("tests", "tests/acceptance") for a in paths) else "partial"
    pruned = 0
    if scope == "full":
        # the regression run is the reference: a result whose test no longer exists (renamed, deleted, a scratch
        # file) would otherwise be counted for ever. Only a full collection can tell which those are.
        current = {item.nodeid for item in session.items}
        for stale in [k for k in data["tests"] if k not in current]:
            del data["tests"][stale]
            pruned += 1
    data.setdefault("runs", []).append({
        "run_id": RUN_ID, "at": datetime.now(UTC).isoformat(timespec="seconds"), "command": "pytest " + " ".join(args),
        "scope": scope, "revision": _git_revision(), "results_of_removed_tests_dropped": pruned,
        "exit_status": int(exitstatus), "counts": counts, "python": platform.python_version(), "platform": platform.platform(),
        "venue": "container" if Path("/.dockerenv").exists() else "host", "external_actions": os.environ["CP_EXTERNAL_ACTIONS"]})
    data["runs"] = data["runs"][-40:]
    path.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8", newline="\n")


@pytest.fixture
def evidence_note(request: pytest.FixtureRequest):
    """Attach measured values or caveats to this test's evidence record."""
    notes: dict[str, Any] = {}
    request.node._evidence_notes = notes  # noqa: SLF001

    def add(**kw: Any) -> None:
        notes.update(kw)

    return add


# ----------------------------------------------------------------------------- infrastructure


def _sandbox_healthy(url: str) -> bool:
    """True only when the CareerPilot sandbox itself answers (an open port alone proves nothing)."""
    import httpx

    try:
        r = httpx.get(url + "/healthz", timeout=2)
        return r.status_code == 200 and r.json().get("service") == "careerpilot-sandbox"
    except Exception:  # noqa: BLE001
        return False


async def _prepare_database() -> None:
    import asyncpg

    plain = TEST_DB_URL.replace("postgresql+asyncpg://", "postgresql://")
    name = re.search(r"/([^/?]+)(\?|$)", plain.split("@", 1)[1]).group(1)
    admin = re.sub(r"/[^/?]+(\?.*)?$", "/postgres", plain)
    # The shared Docker host has put PostgreSQL through crash recovery in the middle of a working session
    # (2026-12-24: more than two minutes before it accepted connections again). Wait for it instead of failing.
    deadline = time.time() + 300
    while True:
        try:
            conn = await asyncpg.connect(admin, timeout=15)
            break
        except asyncpg.CannotConnectNowError:
            if time.time() > deadline:
                raise
            await asyncio.sleep(5)
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    r = await asyncio.to_thread(subprocess.run, [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError("alembic upgrade failed:\n" + r.stdout[-2000:] + r.stderr[-4000:])
    if os.environ.get("CP_TEST_KEEP_DB") != "1":
        conn = await asyncpg.connect(plain, timeout=15)
        try:
            tables = [r["tablename"] for r in await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'")]
            if tables:
                await conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE")
        finally:
            await conn.close()


@pytest.fixture(scope="session", autouse=True)
async def _infrastructure() -> AsyncIterator[None]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        await _prepare_database()
    except (TimeoutError, OSError) as e:
        pytest.exit(f"PostgreSQL is not reachable for the test database ({type(e).__name__}): start it with "
                    "`docker compose -p careerpilot-dev -f infrastructure/docker/compose.dev.yml up -d postgres redis`", returncode=3)
    import redis.asyncio as aioredis

    # the cache shares a Docker VM with other projects: one slow answer must not turn every test into an error
    last: Exception | None = None
    for attempt in range(8):
        r = aioredis.from_url(_redis, socket_timeout=20, socket_connect_timeout=20)
        try:
            await r.flushdb()
            last = None
            break
        except Exception as e:  # noqa: BLE001 - reported below if it never succeeds
            last = e
            await asyncio.sleep(5 + 5 * attempt)
        finally:
            with contextlib.suppress(Exception):
                await r.aclose()
    if last is not None:
        pytest.exit(f"Redis is not answering for the test cache ({type(last).__name__}: {last}); nothing was run", returncode=3)
    yield
    from cp_api.db import dispose
    from cp_api.deps import close_redis

    await close_redis()
    await dispose()


@pytest.fixture(scope="session")
def sandbox_process() -> Iterator[str]:
    """The sandbox ATS and mail sink. Started here unless one is already listening; only our own process is stopped."""
    proc = None
    if not _sandbox_healthy(SANDBOX_URL):
        port = SANDBOX_URL.rsplit(":", 1)[1].split("/")[0]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        log = open(DATA_DIR / "sandbox.log", "w", encoding="utf-8")  # noqa: SIM115
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "cp_sandbox.app:app", "--host", "127.0.0.1", "--port", port,  # noqa: S603
                                 "--log-level", "warning"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.time() + 300  # imports alone have taken over a minute when this machine is busy
        while time.time() < deadline and not _sandbox_healthy(SANDBOX_URL):
            if proc.poll() is not None:
                raise RuntimeError("the sandbox service exited during start; see .cache/test-data/sandbox.log")
            time.sleep(0.2)
        if not _sandbox_healthy(SANDBOX_URL):
            proc.kill()
            raise RuntimeError("the sandbox service did not start within 300 s; see .cache/test-data/sandbox.log")
    yield SANDBOX_URL
    if proc is not None:
        proc.terminate()
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)


class Sandbox:
    def __init__(self, base: str) -> None:
        import httpx

        self.base = base
        self.http = httpx.AsyncClient(base_url=base, timeout=20)

    async def reset(self) -> None:
        (await self.http.post("/_control/reset")).raise_for_status()

    async def fault(self, mode: str, count: int = 1, delay_s: float = 0.0) -> None:
        (await self.http.post("/_control/faults", json={"mode": mode, "count": count, "delay_s": delay_s})).raise_for_status()

    async def stats(self) -> dict[str, Any]:
        return (await self.http.get("/_control/stats")).json()

    async def applications(self) -> list[dict[str, Any]]:
        return (await self.http.get("/ats/applications")).json()

    async def outbox(self) -> list[dict[str, Any]]:
        return (await self.http.get("/mail/outbox")).json()

    async def inject(self, **mail: Any) -> dict[str, Any]:
        r = await self.http.post("/mail/inject", json=mail)
        r.raise_for_status()
        return r.json()

    def llm_url(self, slot: str, kind: str = "openai") -> str:
        """Endpoint of one simulated model provider (``slot``) in the wire format of ``kind``."""
        tail = {"openai": "/v1", "anthropic": "", "gemini": "/v1beta", "ollama": "", "cohere": "", "rest": "", "example": ""}
        return f"{self.base}/llm/{slot}/{kind}{tail.get(kind, '/v1')}"

    async def llm(self, slot: str, **control: Any) -> None:
        (await self.http.post("/_control/llm", json={"slot": slot, **control})).raise_for_status()

    async def llm_requests(self, slot: str | None = None) -> list[dict[str, Any]]:
        r = await self.http.get("/_control/llm/requests", params={"slot": slot} if slot else None)
        return r.json()["requests"]

    def stt_url(self, slot: str, kind: str = "sandbox") -> str:
        tail = {"sandbox": "", "whisper": "/whisper/v1", "azure_speech": "/azure", "google_speech": "/google", "deepgram": "/deepgram",
                "aws_transcribe": "/aws", "custom": "/custom"}
        return f"{self.base}/stt/{slot}{tail[kind]}"

    async def speech(self, audio: Any, transcript: str, speakers: list[str] | None = None) -> str:
        """Tell the speech simulators what is said in ``audio``. Registered for the clip as sent (trimmed to speech) and whole."""
        from cp_gateway import speech as sp

        sent = sp.trim_to_speech(audio, sp.voice_activity(audio))
        for clip in {sent.sha256: sent, audio.sha256: audio}.values():
            r = await self.http.post("/_control/stt/fixtures", json={"audio_sha256": clip.sha256, "transcript": transcript, "speakers": speakers})
            r.raise_for_status()
        return sent.sha256

    async def stt(self, slot: str, **control: Any) -> None:
        await self.llm(f"stt-{slot}", **control)

    async def stt_requests(self, slot: str | None = None) -> list[dict[str, Any]]:
        r = await self.http.get("/_control/llm/requests", params={"slot": slot} if slot else None)
        r.raise_for_status()
        return r.json()["stt"]

    async def aclose(self) -> None:
        await self.http.aclose()


@pytest.fixture
async def sandbox(sandbox_process: str) -> AsyncIterator[Sandbox]:
    sb = Sandbox(sandbox_process)
    await sb.reset()
    yield sb
    await sb.reset()
    await sb.aclose()


# ----------------------------------------------------------------------------- application and API clients


@pytest.fixture(scope="session")
async def app() -> AsyncIterator[Any]:
    from asgi_lifespan import LifespanManager
    from cp_api.main import create_app

    application = create_app()
    async with LifespanManager(application, startup_timeout=60, shutdown_timeout=30):
        yield application


_ip = itertools.count(1)


class Api:
    """A signed-in browser-like client for one user. Sends the CSRF header on unsafe methods."""

    def __init__(self, app: Any, *, ip: str | None = None) -> None:
        import httpx

        n = next(_ip)
        self.ip = ip or f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}"
        self.app = app
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(self.ip, 50000)), base_url="http://testserver", timeout=120)
        self.csrf: str | None = None
        self.user: dict[str, Any] = {}
        self.account: dict[str, Any] = {}
        self.email = ""
        self.password = ""

    @property
    def tenant_id(self) -> uuid.UUID:
        return uuid.UUID(self.account["id"])

    @property
    def user_id(self) -> uuid.UUID:
        return uuid.UUID(self.user["id"])

    @contextlib.asynccontextmanager
    async def stream(self, method: str, path: str, **kw: Any) -> Any:
        """A response whose body arrives as the application sends it. Leaving the block disconnects the client,
        which the application sees as a closed connection (see ``tests.helpers.StreamingASGITransport``)."""
        import httpx

        from tests.helpers import StreamingASGITransport

        headers = dict(kw.pop("headers", {}) or {})
        if self.csrf and method.upper() not in ("GET", "HEAD", "OPTIONS"):
            headers.setdefault("x-csrf-token", self.csrf)
        url = path if path.startswith("/api") else f"/api{path}"
        async with httpx.AsyncClient(transport=StreamingASGITransport(self.app, client=(self.ip, 50000)), base_url="http://testserver",
                                     timeout=120, cookies=self.http.cookies) as client, client.stream(method, url, headers=headers, **kw) as resp:
            yield resp

    async def request(self, method: str, path: str, *, expect: int | tuple[int, ...] | None = None, **kw: Any) -> Any:
        headers = dict(kw.pop("headers", {}) or {})
        if self.csrf and method.upper() not in ("GET", "HEAD", "OPTIONS"):
            headers.setdefault("x-csrf-token", self.csrf)
        url = path if path.startswith("/api") or path.startswith("http") else f"/api{path}"
        r = await self.http.request(method, url, headers=headers, **kw)
        if expect is not None:
            ok = (expect,) if isinstance(expect, int) else expect
            assert r.status_code in ok, f"{method} {url} -> {r.status_code} (expected {expect}): {r.text[:1500]}"
        return r

    async def call(self, method: str, path: str, *, expect: int | tuple[int, ...] = (200, 201, 202), **kw: Any) -> Any:
        r = await self.request(method, path, expect=expect, **kw)
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else r.content

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.call("GET", path, **kw)

    async def post(self, path: str, json: Any = None, **kw: Any) -> Any:
        return await self.call("POST", path, json=json, **kw)

    async def put(self, path: str, json: Any = None, **kw: Any) -> Any:
        return await self.call("PUT", path, json=json, **kw)

    async def patch(self, path: str, json: Any = None, **kw: Any) -> Any:
        return await self.call("PATCH", path, json=json, **kw)

    async def delete(self, path: str, **kw: Any) -> Any:
        return await self.call("DELETE", path, expect=(200, 204), **kw)

    async def register(self, *, email: str | None = None, name: str = "Aarav Deshmukh", account: str | None = None) -> Api:
        self.email = email or f"user-{uuid.uuid4().hex[:12]}@example.com"
        self.password = "Synthetic-" + secrets.token_urlsafe(12) + "-7q"  # generated per test, never a real credential
        d = await self.post("/auth/register", {"email": self.email, "password": self.password, "full_name": name,
                                               "account_name": account or f"Test {uuid.uuid4().hex[:6]}"}, expect=201)
        self.csrf, self.user, self.account = d["csrf_token"], d["user"], d["account"]
        return self

    async def drain(self) -> dict[str, int]:
        """Deliver this tenant's pending outbox events (the worker's job outside tests)."""
        from cp_api.domain import runtime

        return await runtime.drain(tenant_id=self.tenant_id)

    async def aclose(self) -> None:
        await self.http.aclose()


@pytest.fixture
async def make_user(app: Any) -> AsyncIterator[Any]:
    made: list[Api] = []

    async def factory(**kw: Any) -> Api:
        api = await Api(app).register(**kw)
        made.append(api)
        return api

    yield factory
    for a in made:
        await a.aclose()


@pytest.fixture
async def api(make_user: Any) -> Api:
    """A fresh tenant with one owner. Every test gets its own, so tests never share data."""
    return await make_user()


@pytest.fixture
async def anon(app: Any) -> AsyncIterator[Api]:
    a = Api(app)
    yield a
    await a.aclose()
