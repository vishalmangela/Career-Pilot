"""Start the API and the sandbox on the host for browser (Playwright) tests.

    python scripts/e2e_stack.py up [--reset]     # blocks until interrupted; Ctrl+C stops both services
    python scripts/e2e_stack.py down             # stops the services a previous `up` started
    python scripts/e2e_stack.py env              # prints the environment the services run with (no secrets)

The stack is isolated from development and from the pytest suite:

* database ``careerpilot_e2e`` (created and migrated here), Redis database 2, data in ``.cache/e2e-data``;
* ``CP_EXTERNAL_ACTIONS=sandbox`` and model calls / job feeds in sandbox mode, so nothing can reach a real
  mailbox, a real job board or a paid model API. The script refuses to start in ``live`` mode;
* API on 127.0.0.1:4201, sandbox ATS / mail sink / simulated providers on 127.0.0.1:4202. The web app
  (port 4100) proxies ``/api`` to the API, so the browser only ever talks to one origin.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".cache" / "e2e-data"
STATE = DATA / "stack.json"
API_PORT = int(os.environ.get("CP_E2E_API_PORT", "4201"))
SANDBOX_PORT = int(os.environ.get("CP_E2E_SANDBOX_PORT", "4202"))
WEB_ORIGIN = os.environ.get("CP_E2E_WEB_ORIGIN", "http://127.0.0.1:4100")
DEV_DB = os.environ.get("CP_DATABASE_URL", "postgresql+asyncpg://careerpilot:careerpilot-dev-only@127.0.0.1:4132/careerpilot")
E2E_DB = os.environ.get("CP_E2E_DATABASE_URL") or re.sub(r"/([^/?]+)(\?.*)?$", lambda mo: f"/careerpilot_e2e{mo.group(2) or ''}", DEV_DB)
E2E_REDIS = os.environ.get("CP_E2E_REDIS_URL") or re.sub(r"/\d+$", "", os.environ.get("CP_REDIS_URL", "redis://127.0.0.1:4179/0")) + "/2"


def stack_env() -> dict[str, str]:
    if not re.search(r"_e2e(\?|$)", E2E_DB):
        raise SystemExit("the e2e database name must end in _e2e")
    paths = [str(ROOT), *(str(p) for p in sorted((ROOT / "packages").glob("*")) if p.is_dir()),
             *(str(p) for p in sorted((ROOT / "services").glob("*")) if p.is_dir())]
    env = {**os.environ}
    env.update({
        "CP_ENV": "test", "CP_DATABASE_URL": E2E_DB, "CP_REDIS_URL": E2E_REDIS,
        "CP_SANDBOX_URL": f"http://127.0.0.1:{SANDBOX_PORT}", "CP_DATA_DIR": str(DATA),
        "CP_EXTERNAL_ACTIONS": "sandbox", "CP_MODEL_CALLS": "sandbox", "CP_JOB_FEEDS": "sandbox",
        "CP_INLINE_RUNTIME": "true", "CP_TEMPORAL_ENABLED": "false", "CP_LOG_LEVEL": "WARNING", "CP_OTEL_ENDPOINT": "",
        "CP_PUBLIC_URL": f"http://127.0.0.1:{API_PORT}", "CP_WEB_ORIGIN": WEB_ORIGIN, "CP_COOKIE_SECURE": "false",
        # a fixed key that exists only for this throw-away database
        "CP_MASTER_KEY": base64.b64encode(hashlib.sha256(b"careerpilot-e2e-only").digest()).decode(),
        "PYTHONPATH": os.pathsep.join(paths), "PYTHONUTF8": "1",
    })
    if env["CP_EXTERNAL_ACTIONS"] not in ("sandbox", "disabled"):
        raise SystemExit("refusing to start: browser tests never perform live external actions")
    return env


def healthy(url: str, service: str | None = None) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 - fixed local URL
            body = json.loads(r.read().decode() or "{}")
    except Exception:  # noqa: BLE001
        return False
    return body.get("service") == service if service else body.get("status") in ("ok", "ready")


async def prepare_database(env: dict[str, str], reset: bool) -> None:
    import asyncpg

    plain = E2E_DB.replace("postgresql+asyncpg://", "postgresql://")
    name = re.search(r"/([^/?]+)(\?|$)", plain.split("@", 1)[1]).group(1)
    admin = re.sub(r"/[^/?]+(\?.*)?$", "/postgres", plain)
    conn = await asyncpg.connect(admin, timeout=30)
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await conn.execute(f'CREATE DATABASE "{name}"')
            print(f"created database {name}", flush=True)
    finally:
        await conn.close()
    r = await asyncio.to_thread(subprocess.run, [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise SystemExit("alembic upgrade failed:\n" + r.stdout[-2000:] + r.stderr[-4000:])
    print("migrations applied", flush=True)
    if reset:
        conn = await asyncpg.connect(plain, timeout=30)
        try:
            tables = [t["tablename"] for t in await conn.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'")]
            if tables:
                await conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE")
        finally:
            await conn.close()
        print("database emptied", flush=True)
    import redis.asyncio as aioredis

    rc = aioredis.from_url(E2E_REDIS, socket_timeout=5)
    try:
        await rc.flushdb()  # rate-limit windows and working memory of earlier runs
    finally:
        await rc.aclose()


def up(reset: bool) -> int:
    env = stack_env()
    DATA.mkdir(parents=True, exist_ok=True)
    api_url, sbx_url = f"http://127.0.0.1:{API_PORT}", f"http://127.0.0.1:{SANDBOX_PORT}"
    if healthy(api_url + "/healthz") or healthy(sbx_url + "/healthz", "careerpilot-sandbox"):
        print("a stack is already listening on these ports; run `python scripts/e2e_stack.py down` first", file=sys.stderr)
        return 2
    asyncio.run(prepare_database(env, reset))
    procs: list[subprocess.Popen[bytes]] = []
    logs = []
    for name, target, port in (("sandbox", "cp_sandbox.app:app", SANDBOX_PORT), ("api", "cp_api.main:app", API_PORT)):
        log = open(DATA / f"{name}.log", "w", encoding="utf-8")  # noqa: SIM115
        logs.append(log)
        procs.append(subprocess.Popen([sys.executable, "-m", "uvicorn", target, "--host", "127.0.0.1", "--port", str(port),  # noqa: S603
                                       "--log-level", "warning", "--timeout-keep-alive", "75"],  # as in the API image
                                      cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
    STATE.write_text(json.dumps({"pids": [p.pid for p in procs], "api": api_url, "sandbox": sbx_url, "web_origin": WEB_ORIGIN,
                                 "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")

    def stop(*_: object) -> None:
        for p in procs:
            with contextlib.suppress(Exception):
                p.terminate()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    deadline = time.time() + 600  # importing the API can take minutes when the machine is busy
    ready = False
    while time.time() < deadline:
        if any(p.poll() is not None for p in procs):
            break
        if healthy(sbx_url + "/healthz", "careerpilot-sandbox") and healthy(api_url + "/readyz"):
            ready = True
            break
        time.sleep(1)
    if not ready:
        stop()
        print(f"the stack did not become ready; see {DATA / 'api.log'} and {DATA / 'sandbox.log'}", file=sys.stderr)
        return 1
    print(f"READY api={api_url} sandbox={sbx_url} web_origin={WEB_ORIGIN}", flush=True)
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    finally:
        stop()
        for p in procs:
            with contextlib.suppress(Exception):
                p.wait(timeout=15)
        for log in logs:
            log.close()
        with contextlib.suppress(OSError):
            STATE.unlink()
    return 0


def down() -> int:
    if not STATE.exists():
        print("no stack started by this script is recorded")
        return 0
    state = json.loads(STATE.read_text(encoding="utf-8"))
    for pid in state.get("pids", []):  # only the processes `up` started
        with contextlib.suppress(Exception):
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)  # noqa: S603, S607
            else:
                os.kill(pid, signal.SIGTERM)
    with contextlib.suppress(OSError):
        STATE.unlink()
    print("stopped")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("command", choices=["up", "down", "env"])
    ap.add_argument("--reset", action="store_true", help="empty the e2e database before starting")
    args = ap.parse_args()
    if args.command == "down":
        return down()
    if args.command == "env":
        shown = {k: v for k, v in stack_env().items() if k.startswith("CP_") and "KEY" not in k and "SECRET" not in k and "PASSWORD" not in k}
        shown["CP_DATABASE_URL"] = re.sub(r"://[^@]+@", "://***@", shown["CP_DATABASE_URL"])
        print(json.dumps(shown, indent=1, sort_keys=True))
        return 0
    return up(args.reset)


if __name__ == "__main__":
    raise SystemExit(main())
