"""Acceptance tests 23, 24 and 28 - operations on the packaged production stack.

28  Verify clean installation and health checks (also: limits and hardening as the runtime applies them).
24  Restart containers without losing data (also: every service ends by itself on the stop signal).
23  Restore backup into a clean database and compare records.

Two more tests use the same installation for what the development host cannot do, because LibreOffice and
Tesseract exist only in the images: the DOCX export rendered by the sandboxed converter and compared with the
PDF export (the visual-layout part of acceptance test 06), and text read from an image and from a scanned page.

What these tests do
    They install the real production stack (``infrastructure/docker/compose.prod.yml``) with the platform's own
    install script, exactly as the README tells an operator to, and then exercise it through its public HTTP
    address and through the platform's own backup / restore / start scripts.

Isolation
    * The stack runs as the Compose project ``careerpilot-optest`` and nothing else is ever addressed: every
      docker call in this file names that project, so the shared ``careerpilot-dev`` services and other projects'
      containers on the host are never stopped, restarted or removed.
    * Host ports 4310 (application), 4390 (Prometheus) and 4391 (Grafana) - outside the ranges reserved for the
      development stack. Override with CP_OPTEST_HTTP_PORT / CP_OPTEST_PROMETHEUS_PORT / CP_OPTEST_GRAFANA_PORT.
    * Images are tagged ``careerpilot-optest-*:optest`` so locally built ``careerpilot-*:local`` images are untouched.
    * The stack gets a throw-away env file with freshly generated secrets under ``.cache/optest/`` (git-ignored);
      no value from it is printed or recorded. ``CP_EXTERNAL_ACTIONS`` is ``disabled`` and the production stack
      contains no sandbox, so nothing can leave the host.
    * The shared session fixture of ``tests/conftest.py`` (which prepares the development test database) is
      replaced by a no-op for this module: these tests never connect to the development database or Redis.

Opt-in
    The tests build five images and start fifteen containers, so they are not part of the default regression
    run. They are skipped with a recorded reason unless ``CP_RUN_DOCKER_TESTS=1``:

        CP_RUN_DOCKER_TESTS=1 PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/acceptance/test_operations.py -q

    CP_OPTEST_KEEP=1 leaves the stack and its env file in place afterwards (for inspection). Remove it with
        docker compose -p careerpilot-optest down -v --remove-orphans

    CP_OPTEST_SHELL=bash runs the Bash operator scripts instead of the PowerShell ones on Windows (Git Bash).
    That is not a supported host for them - they are written for Linux - but it is the only way to execute them
    on a machine without Linux; the evidence records which scripts ran and under what.

Evidence label: ``local`` - a real stack on this machine, no external service involved.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import usable_bash

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "careerpilot-optest"
COMPOSE_FILE = ROOT / "infrastructure" / "docker" / "compose.prod.yml"
WORK = ROOT / ".cache" / "optest"
ENV_FILE = WORK / "stack.env"
BACKUPS = WORK / "backups"
LOGS = WORK / "logs"
# which family of operator scripts runs: PowerShell on Windows, Bash elsewhere, unless CP_OPTEST_SHELL says otherwise
SHELL = (os.environ.get("CP_OPTEST_SHELL") or ("powershell" if os.name == "nt" else "bash")).lower()
SCRIPT_EXT = "sh" if SHELL == "bash" else "ps1"
SCRIPT_HOST = ("Git Bash on Windows (not a supported host for the Bash scripts)" if SHELL == "bash" and os.name == "nt"
               else "Bash" if SHELL == "bash" else "Windows PowerShell")

HTTP_PORT = int(os.environ.get("CP_OPTEST_HTTP_PORT", "4310"))
PROMETHEUS_PORT = int(os.environ.get("CP_OPTEST_PROMETHEUS_PORT", "4390"))
GRAFANA_PORT = int(os.environ.get("CP_OPTEST_GRAFANA_PORT", "4391"))
HTTPS_PORT = int(os.environ.get("CP_OPTEST_HTTPS_PORT", "4343"))
TLS_FILE = ROOT / "infrastructure" / "docker" / "compose.tls.yml"
BASE = f"http://127.0.0.1:{HTTP_PORT}"

LONG_RUNNING = {"postgres", "redis", "api", "worker", "web", "converter", "edge", "temporal-postgres", "temporal",
                "otel-collector", "prometheus", "grafana"}
ONE_SHOT = {"migrate", "temporal-schema", "temporal-namespace"}
OWN_IMAGES = ("api", "worker", "web", "converter")   # built from this repository; must not run as root
VOLUMES = {"cp_pg", "cp_data", "cp_temporal_pg", "cp_prometheus", "cp_grafana", "cp_edge_data", "cp_edge_config"}

# Budgets in seconds. They are deliberately far below the pytest timeout so that a hung step fails here, where
# the teardown still runs, instead of the whole process being killed with the stack left behind.
T_INSTALL = 100 * 60
T_STEP = 20 * 60
T_QUICK = 5 * 60

pytestmark = [pytest.mark.docker, pytest.mark.evidence("local"), pytest.mark.timeout(4 * 3600)]

assert PROJECT.startswith("careerpilot-") and PROJECT != "careerpilot-dev"  # never the shared development project


@pytest.fixture(scope="session", autouse=True)
def _infrastructure() -> Iterator[None]:
    """Replaces the shared session fixture for this module: no development database, no development Redis."""
    yield


# ----------------------------------------------------------------------------- running commands

_seq = 0


@dataclass
class Done:
    code: int
    out: str
    err: str
    seconds: float
    label: str

    def tail(self, n: int = 2500) -> str:
        return f"--- stdout\n{self.out[-n:]}\n--- stderr\n{self.err[-n:]}"


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)  # noqa: S603, S607
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, 9)
    with contextlib.suppress(Exception):
        proc.wait(30)


def clean_environment() -> dict[str, str]:
    """This process's environment without any ``CP_`` variable.

    The test session sets a dozen of them for the development test environment (a well-known master key,
    ``CP_EXTERNAL_ACTIONS=sandbox``, ``CP_PUBLIC_URL=http://testserver`` ...) and Docker Compose prefers a variable of
    the calling shell to the same key in the env file. An operator's shell on a clean host has none of them, and
    the stack under test must be configured by its env file alone."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("CP_")}


def run(cmd: list[str], *, label: str, timeout: float, env: dict[str, str] | None = None, stdin: str | None = None,
        check: bool = True) -> Done:
    """Run a command with its output in files (never pipes: a surviving grandchild cannot block the test).

    The whole process tree is killed when the budget is exceeded."""
    global _seq  # noqa: PLW0603
    _seq += 1
    LOGS.mkdir(parents=True, exist_ok=True)
    stem = LOGS / f"{_seq:03d}-{re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-')}"
    out_path, err_path, in_path = stem.with_suffix(".out"), stem.with_suffix(".err"), stem.with_suffix(".in")
    started = time.monotonic()
    with out_path.open("wb") as out, err_path.open("wb") as err:
        if stdin is not None:
            in_path.write_text(stdin, encoding="utf-8", newline="\n")
        with (in_path.open("rb") if stdin is not None else open(os.devnull, "rb")) as inp:
            proc = subprocess.Popen(cmd, cwd=ROOT, env={**clean_environment(), **(env or {})}, stdin=inp, stdout=out, stderr=err,  # noqa: S603
                                    start_new_session=os.name != "nt")
            try:
                code = proc.wait(timeout)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                code = -9
    done = Done(code, out_path.read_text("utf-8", "replace"), err_path.read_text("utf-8", "replace"),
                round(time.monotonic() - started, 1), label)
    if stdin is not None:
        in_path.unlink(missing_ok=True)
    if code == -9:
        raise AssertionError(f"{label}: no result after {timeout:.0f} s (process tree killed)\n{done.tail()}")
    if check and code != 0:
        raise AssertionError(f"{label}: exit status {code}\n{done.tail()}")
    return done


def compose(*args: str, label: str, timeout: float = T_QUICK, check: bool = True, stdin: str | None = None,
            env: dict[str, str] | None = None) -> Done:
    """docker compose for the test project only."""
    return run(["docker", "compose", "-p", PROJECT, "--env-file", str(ENV_FILE), "-f", str(COMPOSE_FILE), *args],
               label=label, timeout=timeout, check=check, stdin=stdin, env=env)


def script(name: str, *, windows: list[str], posix: list[str], label: str, timeout: float,
           env: dict[str, str] | None = None, check: bool = True, stdin: str | None = None) -> Done:
    """Run one of the platform's operator scripts (PowerShell on Windows, Bash elsewhere) against the test stack."""
    scoped = {"CP_ENV_FILE": str(ENV_FILE), "CP_COMPOSE_PROJECT": PROJECT, "CP_BACKUP_DIR": str(BACKUPS), **(env or {})}
    if SHELL == "bash" and os.name == "nt":
        # Git Bash rewrites arguments that look like POSIX paths before it starts docker.exe. Paths inside the
        # ops container (/opt/ops/..., /backups/..., /data) must reach docker unchanged, as they do on Linux.
        scoped.update({"CP_ENV_FILE": ENV_FILE.as_posix(), "CP_BACKUP_DIR": BACKUPS.as_posix(),
                       "MSYS2_ARG_CONV_EXCL": "/opt;/backups;/data"})
        cmd = [usable_bash() or "bash", (ROOT / "scripts" / f"{name}.sh").as_posix(), *posix]
    elif SHELL != "bash":
        shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        cmd = [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
               str(ROOT / "scripts" / f"{name}.ps1"), *windows]
    else:
        cmd = ["bash", str(ROOT / "scripts" / f"{name}.sh"), *posix]
    return run(cmd, label=label, timeout=timeout, env=scoped, check=check, stdin=stdin)


# ----------------------------------------------------------------------------- the stack


def env_value(key: str) -> str:
    """Value of a key in the test env file. Callers never print or record what this returns."""
    value = ""
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        m = re.match(rf"\s*{re.escape(key)}\s*=\s*(.*)$", line)
        if m:
            value = m.group(1).strip()
    return value


def render_env(template: str, overrides: dict[str, str]) -> str:
    """The template with the given keys set (first active assignment replaced, otherwise appended)."""
    lines = template.splitlines()
    for key, value in overrides.items():
        for i, line in enumerate(lines):
            if re.match(rf"\s*{re.escape(key)}\s*=", line):
                lines[i] = f"{key}={value}"
                break
        else:
            lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def port_free(port: int) -> bool:
    with contextlib.closing(socket.socket()) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) != 0


def project_volumes() -> set[str]:
    out = run(["docker", "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}"],
              label="volume ls", timeout=120).out
    # named volumes only: an image's anonymous volumes are not part of the installation's data
    return {v.strip().removeprefix(f"{PROJECT}_") for v in out.splitlines() if v.strip().startswith(f"{PROJECT}_")}


def ps() -> dict[str, dict[str, Any]]:
    """Service name -> container state of the test project (stopped containers included)."""
    out = compose("ps", "-a", "--format", "json", label="ps").out.strip()
    if not out:
        return {}
    items = json.loads(out) if out.startswith("[") else [json.loads(line) for line in out.splitlines() if line.strip()]
    return {i["Service"]: i for i in items}


def http_ready(timeout: float) -> float:
    """Wait until the application reports ready through the reverse proxy; returns the seconds waited."""
    import httpx

    started, last = time.monotonic(), "no answer"
    while time.monotonic() - started < timeout:
        try:
            r = httpx.get(f"{BASE}/readyz", timeout=8)
            if r.status_code == 200:
                return round(time.monotonic() - started, 1)
            last = f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            last = type(e).__name__
        time.sleep(4)
    state = {name: f"{c.get('State')}/{c.get('Health') or '-'}" for name, c in ps().items()}
    raise AssertionError(f"the application was not ready after {timeout:.0f} s ({last}); containers: {state}")


def settle(timeout: float = 420) -> dict[str, dict[str, Any]]:
    """Wait until every long-running service is running and, where a health check exists, healthy."""
    deadline = time.monotonic() + timeout
    pending: dict[str, str] = {}
    while True:
        state = ps()
        pending = {n: f"{state.get(n, {}).get('State', 'missing')}/{state.get(n, {}).get('Health') or '-'}"
                   for n in LONG_RUNNING
                   if state.get(n, {}).get("State") != "running" or state[n].get("Health") not in ("", "healthy", None)}
        if not pending:
            return state
        if time.monotonic() > deadline:
            raise AssertionError(f"services not healthy after {timeout:.0f} s: {pending}")
        time.sleep(5)


def psql(sql: str, *, database: str | None = None, label: str = "psql") -> list[list[str]]:
    """Run SQL inside the stack's own database container; rows as lists of text columns."""
    user = env_value("CP_POSTGRES_USER") or "careerpilot"
    db = database or env_value("CP_POSTGRES_DB") or "careerpilot"
    out = compose("exec", "-T", "postgres", "psql", "-X", "-q", "-At", "-F", "|", "-v", "ON_ERROR_STOP=1", "-U", user,
                  "-d", db, "-f", "-", label=label, stdin=sql).out
    return [line.split("|") for line in out.splitlines() if line.strip()]


def table_snapshot() -> dict[str, tuple[int, str]]:
    """Every table of the application schema -> (row count, order-independent checksum of all rows).

    Computed here, independently of the checksums the backup tool writes into its manifest."""
    tables = [r[0] for r in psql("select tablename from pg_tables where schemaname = 'public' order by 1;", label="tables")]
    if not tables:
        return {}
    for t in tables:
        assert re.fullmatch(r"[a-z_][a-z0-9_]*", t), f"unexpected table name {t!r}"
    parts = [f"select '{t}', count(*)::text, coalesce(md5(string_agg(h, '' order by h)), '-') "  # noqa: S608 - names validated above
             f"from (select md5(x::text) as h from public.\"{t}\" x) s" for t in tables]
    rows = psql(" union all ".join(parts) + ";", label="table snapshot")
    snap = {r[0]: (int(r[1]), r[2]) for r in rows}
    assert set(snap) == set(tables)
    return snap


_FILES = """
import hashlib, json, os
out = {}
for d, _, names in os.walk('/data'):
    for n in names:
        p = os.path.join(d, n)
        if os.path.islink(p):
            continue
        h = hashlib.sha256()
        with open(p, 'rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):
                h.update(block)
        out[os.path.relpath(p, '/data')] = [os.path.getsize(p), h.hexdigest()]
print('FILES ' + json.dumps(out, sort_keys=True))
"""


def data_files() -> dict[str, list[Any]]:
    """Every file in the document volume -> [size, SHA-256], read by a one-off container of the ops image."""
    code = f"exec(bytes.fromhex('{_FILES.encode().hex()}').decode())"   # hex: immune to any quoting rule on the way
    out = compose("run", "--rm", "-T", "--no-deps", "ops", "-c", code, label="data files", timeout=T_STEP).out
    line = next(ln for ln in out.splitlines() if ln.startswith("FILES "))
    return json.loads(line[6:])


def runtime_settings() -> dict[str, dict[str, Any]]:
    """Service name -> what the container runtime actually applies (limits, hardening, last exit).

    Only the named fields are read: a full ``docker inspect`` also holds the container's environment."""
    ids = run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"],
              label="container ids", timeout=120).out.split()
    if not ids:
        return {}
    fmt = ('{{index .Config.Labels "com.docker.compose.service"}}|{{.HostConfig.Memory}}|{{.HostConfig.NanoCpus}}|'
           "{{.HostConfig.ReadonlyRootfs}}|{{json .HostConfig.CapDrop}}|{{json .HostConfig.SecurityOpt}}|"
           "{{.State.Status}}|{{.State.ExitCode}}|{{.State.OOMKilled}}")
    out = run(["docker", "inspect", "--format", fmt, *ids], label="runtime settings", timeout=120).out
    settings: dict[str, dict[str, Any]] = {}
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) != 9:
            continue
        settings[parts[0]] = {
            "memory": int(parts[1] or 0), "nano_cpus": int(parts[2] or 0), "read_only": parts[3] == "true",
            "cap_drop": json.loads(parts[4]) or [], "security_opt": json.loads(parts[5]) or [],
            "status": parts[6], "exit_code": int(parts[7] or 0), "oom_killed": parts[8] == "true"}
    return settings


def images_in_use() -> dict[str, tuple[str, str]]:
    """Service name -> (id of the image its container was created from, the image reference it was started with)."""
    ids = run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"],
              label="container ids", timeout=120).out.split()
    if not ids:
        return {}
    fmt = '{{index .Config.Labels "com.docker.compose.service"}}|{{.Image}}|{{.Config.Image}}'
    out = run(["docker", "inspect", "--format", fmt, *ids], label="images in use", timeout=120).out
    return {a: (b, c) for a, b, c in (line.strip().split("|") for line in out.splitlines() if line.count("|") == 2)}


def image_field(reference: str, template: str = "{{.Id}}") -> str:
    """One field of a local image, or an empty string when no image has that reference."""
    done = run(["docker", "image", "inspect", "--format", template, reference], label=f"image {reference}", timeout=120, check=False)
    return done.out.strip() if done.code == 0 else ""


def image_content(reference: str) -> str:
    """What an image holds: a hash over its layers and its configuration (labels, command, environment).

    The image id is not that. With build attestations the id names an index that also carries the build record,
    so building the same thing twice gives two ids for identical content, and Compose rightly keeps a container
    whose image content did not change."""
    held = image_field(reference, "{{json .RootFS.Layers}}|{{json .Config}}")
    return hashlib.sha256(held.encode()).hexdigest() if held else ""


def stop_writers() -> None:
    """Stop the only two services that write to the application database, so that a snapshot is exact."""
    compose("stop", "api", "worker", label="stop api worker", timeout=T_STEP)


def start_all() -> float:
    compose("up", "-d", label="up", timeout=T_STEP)
    waited = http_ready(T_STEP)
    settle()
    return waited


def diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    return {k: (a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


@dataclass
class Stack:
    install_seconds: float
    ready_seconds: float
    versions: dict[str, str] = field(default_factory=dict)


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    if os.environ.get("CP_RUN_DOCKER_TESTS") != "1":
        pytest.skip("opt-in: set CP_RUN_DOCKER_TESTS=1 to run - builds five images and starts the complete production "
                    f"stack as Compose project {PROJECT}; not part of the default regression run")
    if not shutil.which("docker"):
        pytest.skip("docker is not installed on this machine")
    if subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, timeout=60, check=False).returncode != 0:  # noqa: S603, S607
        pytest.skip("the Docker daemon is not reachable")
    if not (ROOT / "apps" / "web" / "package.json").exists():
        pytest.skip("apps/web is not present yet: the web image cannot be built")
    if SHELL == "bash" and not usable_bash():
        pytest.skip("bash is needed to run the operator scripts")

    # ---- a clean slate for this project only (also removes what a killed or kept earlier run left behind)
    WORK.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(LOGS, ignore_errors=True)
    shutil.rmtree(BACKUPS, ignore_errors=True)
    BACKUPS.mkdir(parents=True, exist_ok=True)
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    ENV_FILE.write_text(render_env(template, {
        "CP_PUBLIC_URL": BASE, "CP_HTTP_BIND": f"127.0.0.1:{HTTP_PORT}", "CP_SITE_ADDRESS": "", "CP_COOKIE_SECURE": "false",
        "CP_PROMETHEUS_BIND": f"127.0.0.1:{PROMETHEUS_PORT}", "CP_GRAFANA_BIND": f"127.0.0.1:{GRAFANA_PORT}",
        "CP_IMAGE_PREFIX": PROJECT, "CP_VERSION": "optest", "CP_EXTERNAL_ACTIONS": "disabled",
        # never the operator's real integration secrets: point the optional secrets file at a path that does not exist
        "CP_SECRETS_ENV_FILE": (WORK / "no-integration-secrets.env").as_posix(),
        "CP_BACKUP_DIR": BACKUPS.as_posix(),
    }), encoding="utf-8", newline="\n")
    compose("down", "-v", "--remove-orphans", label="clean slate", timeout=T_STEP, check=False)
    assert project_volumes() == set(), "volumes of an earlier run are still present"
    busy = [p for p in (HTTP_PORT, PROMETHEUS_PORT, GRAFANA_PORT) if not port_free(p)]
    if busy:
        ENV_FILE.unlink(missing_ok=True)
        pytest.skip(f"host port(s) {busy} are in use; set CP_OPTEST_HTTP_PORT / CP_OPTEST_PROMETHEUS_PORT / CP_OPTEST_GRAFANA_PORT")

    keep = os.environ.get("CP_OPTEST_KEEP") == "1"
    try:
        # ---- the documented installation path: generated secrets, build, `up -d`, wait for readiness
        try:
            done = script("install", windows=[], posix=[], label="install script", timeout=T_INSTALL)
        except AssertionError as e:
            logs = compose("logs", "--no-color", "--tail", "40", "migrate", "api", "worker", "temporal-schema",
                           label="logs after failed install", check=False)
            raise AssertionError(f"{e}\n--- container logs\n{logs.out[-4000:]}") from None
        ready = http_ready(T_QUICK)
        versions = {
            "docker": run(["docker", "version", "--format", "{{.Server.Version}}"], label="docker version", timeout=120).out.strip(),
            "compose": run(["docker", "compose", "version", "--short"], label="compose version", timeout=120).out.strip(),
        }
        yield Stack(install_seconds=done.seconds, ready_seconds=ready, versions=versions)
    finally:
        if not keep:
            compose("down", "-v", "--remove-orphans", label="teardown", timeout=T_STEP, check=False)
            if os.environ.get("CP_OPTEST_REMOVE_IMAGES") == "1":
                for name in (*OWN_IMAGES, "ops"):
                    run(["docker", "image", "rm", f"{PROJECT}-{name}:optest"], label=f"remove image {name}", timeout=300, check=False)
            ENV_FILE.unlink(missing_ok=True)   # generated throw-away secrets
            shutil.rmtree(BACKUPS, ignore_errors=True)


# ----------------------------------------------------------------------------- the first owner and seeded data


@dataclass
class Owner:
    email: str
    password: str   # generated for this run, never a real credential
    client: Any
    csrf: str
    user_id: str
    account_id: str
    refused_without_token: int
    refused_with_wrong_token: int
    refused_second_owner: int
    script_refused_second_owner: bool
    bootstrap_seconds: float

    def post(self, path: str, **kw: Any) -> Any:
        return self.client.post(path, headers={"x-csrf-token": self.csrf}, **kw)

    def put(self, path: str, **kw: Any) -> Any:
        return self.client.put(path, headers={"x-csrf-token": self.csrf}, **kw)


def _client() -> Any:
    import httpx

    return httpx.Client(base_url=BASE, timeout=120, follow_redirects=False)


@pytest.fixture(scope="module")
def owner(stack: Stack) -> Iterator[Owner]:
    """Create the first owner with the platform's bootstrap script, which uses the one-time token inside the
    API container. The answers go to the script on standard input; nothing secret is on a command line."""
    email = f"owner-{secrets.token_hex(5)}@example.com"
    password = "Synthetic-" + secrets.token_urlsafe(14) + "-7q"
    name = "Aarav Deshmukh"
    body = {"email": email, "password": password, "full_name": name, "account_name": "Operations test"}
    token = env_value("CP_BOOTSTRAP_TOKEN")
    assert len(token) >= 24, "the install script did not generate a bootstrap token"
    c = _client()
    try:
        without = c.post("/api/auth/register", json=body).status_code
        wrong = c.post("/api/auth/register", json={**body, "bootstrap_token": "not-the-token-" + secrets.token_hex(8)}).status_code
        short = script("bootstrap-owner", windows=[], posix=[], label="bootstrap-owner short password", timeout=T_QUICK,
                       stdin=f"{email}\n{name}\ntoo-short\n", check=False)
        assert short.code != 0 and "12 characters" in short.out + short.err, f"a short password was not refused by the script\n{short.tail(600)}"
        done = script("bootstrap-owner", windows=[], posix=[], label="bootstrap-owner script", timeout=T_QUICK,
                      stdin=f"{email}\n{name}\n{password}\n")
        said = done.out + done.err
        assert f"owner account created for {email}" in said, f"the bootstrap script did not report the new owner\n{done.tail(600)}"
        assert password not in said and token not in said, "the bootstrap script printed a secret"
        again = script("bootstrap-owner", windows=[], posix=[], label="bootstrap-owner second run", timeout=T_QUICK, check=False,
                       stdin=f"second-{secrets.token_hex(5)}@example.com\n{name}\n{password}\n")
        assert token not in again.out + again.err
        r = c.post("/api/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, f"signing in as the owner the script created failed: HTTP {r.status_code} {r.text[:300]}"
        csrf = r.json()["csrf_token"]
        me = c.get("/api/auth/me").json()
        with _client() as other:
            second = other.post("/api/auth/register", json={
                **body, "email": f"second-{secrets.token_hex(5)}@example.com", "bootstrap_token": token}).status_code
        yield Owner(email=email, password=password, client=c, csrf=csrf, user_id=me["user"]["id"],
                    account_id=me["account"]["id"], refused_without_token=without, refused_with_wrong_token=wrong,
                    refused_second_owner=second,
                    script_refused_second_owner=again.code != 0 and "refused the request (HTTP 403)" in again.out + again.err,
                    bootstrap_seconds=done.seconds)
    finally:
        c.close()


@dataclass
class Seed:
    uploads: dict[str, str]   # document id -> SHA-256 of the bytes that were uploaded
    facts: int


@pytest.fixture(scope="module")
def seeded(stack: Stack, owner: Owner) -> Seed:
    """Synthetic candidate data: two uploaded documents (DOCX and text), extracted facts, preferences."""
    from tests.fixtures import synthetic

    uploads: dict[str, str] = {}
    for name, mime, content in (
        ("aarav-resume.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", synthetic.resume_docx()),
        ("aarav-resume.txt", "text/plain", synthetic.resume_txt()),
    ):
        r = owner.post("/api/profile/documents", files={"file": (name, content, mime)}, data={"kind": "resume", "extract": "true"})
        assert r.status_code == 201, f"upload of {name} failed: HTTP {r.status_code} {r.text[:300]}"
        uploads[r.json()["document"]["id"]] = hashlib.sha256(content).hexdigest()
    prefs = owner.client.get("/api/profile/preferences")
    assert prefs.status_code == 200, prefs.text[:300]
    r = owner.put("/api/profile/preferences", json={**prefs.json(), "target_roles": ["Cloud Operations Head"], "locations": ["Mumbai", "Remote"],
                                                    "notice_days": 60, "timezone": "Asia/Kolkata"})
    assert r.status_code == 200, f"saving preferences failed: HTTP {r.status_code} {r.text[:300]}"
    facts = owner.client.get("/api/profile/facts")
    assert facts.status_code == 200 and len(facts.json()) > 0, "the synthetic resume produced no facts"
    quiet()
    return Seed(uploads=uploads, facts=len(facts.json()))


def quiet(timeout: float = 150) -> bool:
    """Wait until the worker has finished reacting to what was just written (two identical snapshots in a row)."""
    deadline, previous = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        current = table_snapshot()
        if current == previous:
            return True
        previous = current
        time.sleep(6)
    return False


def view(c: Any) -> dict[str, Any]:
    """What the signed-in owner can see through the public API: identity, documents (with content hashes),
    facts and preferences. Used to compare the installation before and after an operation."""
    me = c.get("/api/auth/me")
    assert me.status_code == 200, f"the session is no longer accepted: HTTP {me.status_code} {me.text[:200]}"
    docs = c.get("/api/profile/documents")
    facts = c.get("/api/profile/facts")
    prefs = c.get("/api/profile/preferences")
    assert docs.status_code == facts.status_code == prefs.status_code == 200
    content = {}
    for d in docs.json():
        dl = c.get(f"/api/profile/documents/{d['id']}/download")
        assert dl.status_code == 200, f"document {d['filename']} cannot be downloaded: HTTP {dl.status_code}"
        content[d["id"]] = hashlib.sha256(dl.content).hexdigest()
    m = me.json()
    return {
        "user": m["user"]["id"], "email": m["user"]["email"], "account": m["account"]["id"], "role": m["role"],
        "documents": sorted((d["id"], d["filename"]) for d in docs.json()), "content": content,
        "facts": sorted(facts.json(), key=lambda f: f["id"]), "preferences": prefs.json(),
    }


@contextlib.contextmanager
def login(owner: Owner) -> Iterator[Any]:
    """A second, fresh session for the owner, signed in with the password; closed on exit.

    (httpx refuses ``with client:`` once the client has sent a request, so this is its own context manager.)"""
    c = _client()
    try:
        r = c.post("/api/auth/login", json={"email": owner.email, "password": owner.password})
        assert r.status_code == 200, f"signing in with the owner's password failed: HTTP {r.status_code} {r.text[:200]}"
        yield c
    finally:
        c.close()


# ----------------------------------------------------------------------------- AT-28


@pytest.mark.acceptance(28)
def test_at28_clean_installation_and_health_checks(stack: Stack, owner: Owner, evidence_note: Any) -> None:
    """A clean host: the install script generates the configuration, builds, starts, and every service reports
    healthy; the installation is closed, non-root, and cannot act on the outside world."""
    import httpx

    # -- what was installed
    services = set(compose("config", "--services", label="config services").out.split())
    assert services == LONG_RUNNING | ONE_SHOT, f"unexpected service set: {sorted(services ^ (LONG_RUNNING | ONE_SHOT))}"
    assert "sandbox" not in services, "the simulated job board / mail sink must not be part of a production stack"
    assert project_volumes() == VOLUMES, f"persistent volumes: {sorted(project_volumes() ^ VOLUMES)}"
    assert not [k for k in ("CP_MASTER_KEY", "CP_POSTGRES_PASSWORD", "CP_REDIS_PASSWORD", "CP_TEMPORAL_DB_PASSWORD",
                            "CP_GRAFANA_ADMIN_PASSWORD", "CP_BOOTSTRAP_TOKEN")
                if env_value(k).startswith("CHANGE_ME") or not env_value(k)], "the install script left a placeholder secret"

    # -- every container is up and healthy; the one-shot jobs finished successfully
    state = settle()
    for name in ONE_SHOT:
        assert state[name]["State"] == "exited" and int(state[name]["ExitCode"]) == 0, \
            f"one-shot service {name}: {state[name]['State']} exit {state[name].get('ExitCode')}"
    health = {n: state[n].get("Health") or "no health check" for n in sorted(LONG_RUNNING)}
    for name in ("postgres", "redis", "api", "worker", "web", "converter", "edge", "temporal", "prometheus", "grafana"):
        assert health[name] == "healthy", f"{name} has no passing health check: {health[name]}"

    # -- health and readiness through the public address
    assert httpx.get(f"{BASE}/healthz", timeout=15).status_code == 200
    ready = httpx.get(f"{BASE}/readyz", timeout=15)
    assert ready.status_code == 200 and ready.json()["status"] == "ready", ready.text[:300]
    checks = ready.json()["checks"]
    deadline = time.monotonic() + 150
    while checks.get("worker") == "not_seen" and time.monotonic() < deadline:   # the worker reports in once a minute
        time.sleep(5)
        checks = httpx.get(f"{BASE}/readyz", timeout=15).json()["checks"]
    assert checks.get("database") == "ok" and checks.get("redis") == "ok", checks
    assert checks.get("schema") not in (None, "missing"), "the database has no schema revision"
    assert checks.get("worker") not in (None, "not_seen", "inline"), f"no background worker has reported in: {checks}"
    home = httpx.get(f"{BASE}/", timeout=60, follow_redirects=True)
    assert home.status_code == 200 and "text/html" in home.headers.get("content-type", ""), f"web UI: HTTP {home.status_code}"
    assert httpx.get(f"{BASE}/metrics", timeout=15).status_code == 404, "/metrics must not be reachable from outside"
    assert httpx.get(f"{BASE}/api/auth/me", timeout=15).status_code == 401, "an anonymous caller must not get a session"

    # -- closed installation: only the one-time token creates the first owner, and only once
    assert owner.refused_without_token == 403, f"registration without the token: HTTP {owner.refused_without_token}"
    assert owner.refused_with_wrong_token == 403, f"registration with a wrong token: HTTP {owner.refused_with_wrong_token}"
    assert owner.refused_second_owner == 403, f"the bootstrap token worked a second time: HTTP {owner.refused_second_owner}"
    assert owner.script_refused_second_owner, "the bootstrap script created, or did not clearly refuse, a second owner"
    me = owner.client.get("/api/auth/me").json()
    assert me["role"] == "owner" and me["user"]["email"] == owner.email
    assert me["environment"] == {"external_actions": "disabled", "env": "production"}, me["environment"]

    # -- our own images do not run as root, and their root file system is read-only
    users = {}
    for name in OWN_IMAGES:
        uid = compose("exec", "-T", name, "id", "-u", label=f"uid {name}").out.strip()
        users[name] = uid
        assert uid.isdigit() and uid != "0", f"{name} runs as uid {uid!r}"
        write = compose("exec", "-T", name, "sh", "-c", "touch /cp-write-probe", label=f"read-only {name}", check=False)
        assert write.code != 0, f"{name}: the root file system is writable"

    # -- the converter answers its contract from the API's network position and is isolated from everything else
    probe = ("import docx, io, urllib.request as u\n"
             "d = docx.Document(); d.add_paragraph('Synthetic conversion probe'); b = io.BytesIO(); d.save(b)\n"
             "r = u.urlopen(u.Request('http://converter:4105/convert', data=b.getvalue(), method='POST'), timeout=120)\n"
             "body = r.read(); print('CONVERT', r.status, body[:5].decode('latin-1'), len(body))\n")
    out = compose("exec", "-T", "api", "python", "-c", f"exec(bytes.fromhex('{probe.encode().hex()}').decode())",
                  label="converter probe", timeout=T_QUICK).out
    conv = next(ln for ln in out.splitlines() if ln.startswith("CONVERT ")).split()
    assert conv[1] == "200" and conv[2] == "%PDF-" and int(conv[3]) > 500, f"converter answered {conv[1:]}"
    container = compose("ps", "-q", "converter", label="converter id").out.strip()
    nets = json.loads(run(["docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container],
                          label="converter networks", timeout=120).out)
    assert set(nets) == {f"{PROJECT}_convert"}, f"the converter is attached to {sorted(nets)}"
    internal = run(["docker", "network", "inspect", "--format", "{{.Internal}}", f"{PROJECT}_convert"],
                   label="convert network", timeout=120).out.strip()
    assert internal == "true", "the converter's network must have no route out"
    reach = ("import socket\n"
             "try:\n"
             "    socket.create_connection(('postgres', 5432), 4); print('REACH yes')\n"
             "except OSError as e:\n"
             "    print('REACH no', type(e).__name__)\n")
    out = compose("exec", "-T", "converter", "python3", "-c", f"exec(bytes.fromhex('{reach.encode().hex()}').decode())",
                  label="converter isolation").out
    assert "REACH no" in out, "the converter can reach the database"

    # -- monitoring: Prometheus scrapes the API and loaded the alert rules; Grafana has the dashboard
    prom = f"http://127.0.0.1:{PROMETHEUS_PORT}"
    targets: dict[str, str] = {}
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        active = httpx.get(f"{prom}/api/v1/targets", params={"state": "active"}, timeout=15).json()["data"]["activeTargets"]
        targets = {t["labels"]["job"]: t["health"] for t in active}
        if targets.get("careerpilot-api") == "up" and targets.get("prometheus") == "up":
            break
        time.sleep(5)
    assert targets.get("careerpilot-api") == "up", f"Prometheus does not scrape the API: {targets}"
    groups = httpx.get(f"{prom}/api/v1/rules", timeout=15).json()["data"]["groups"]
    rules = [r for g in groups for r in g["rules"]]
    assert {g["name"] for g in groups} >= {"careerpilot-availability", "careerpilot-http"} and rules, "alert rules are not loaded"
    assert not [r["name"] for r in rules if r.get("health") == "err"], "an alert rule fails to evaluate"
    seen = httpx.get(f"{prom}/api/v1/query", params={"query": "sum(cp_http_requests_total)"}, timeout=15).json()
    assert seen["data"]["result"], "the API's request counter is not in Prometheus"
    graf = f"http://127.0.0.1:{GRAFANA_PORT}"
    gh = httpx.get(f"{graf}/api/health", timeout=15)
    assert gh.status_code == 200 and gh.json().get("database") == "ok", gh.text[:200]
    dash = httpx.get(f"{graf}/api/dashboards/uid/careerpilot-overview", timeout=15,
                     auth=(env_value("CP_GRAFANA_ADMIN_USER") or "admin", env_value("CP_GRAFANA_ADMIN_PASSWORD")))
    assert dash.status_code == 200, f"the provisioned dashboard is missing: HTTP {dash.status_code}"
    assert httpx.get(f"{graf}/api/dashboards/uid/careerpilot-overview", timeout=15).status_code in (401, 403), \
        "Grafana serves dashboards without signing in"

    # -- limits and hardening as the runtime applies them, not only as the compose file states them
    applied = runtime_settings()
    for name in sorted(LONG_RUNNING):
        assert applied[name]["memory"] > 0 and applied[name]["nano_cpus"] > 0, f"{name} runs without a memory or CPU limit"
        assert not applied[name]["oom_killed"], f"{name} was killed for exceeding its memory limit"
    for name in OWN_IMAGES:
        a = applied[name]
        assert a["read_only"], f"{name} has a writable root file system"
        assert "ALL" in a["cap_drop"], f"{name} keeps Linux capabilities: {a['cap_drop']}"
        assert any("no-new-privileges" in o for o in a["security_opt"]), f"{name} may gain privileges: {a['security_opt']}"
    limits = {n: {"memory_mb": applied[n]["memory"] // (1024 * 1024), "cpus": round(applied[n]["nano_cpus"] / 1e9, 2)}
              for n in sorted(LONG_RUNNING)}

    evidence_note(
        project=PROJECT, install_script=f"scripts/install.{SCRIPT_EXT}", script_host=SCRIPT_HOST,
        bootstrap_script=f"scripts/bootstrap-owner.{SCRIPT_EXT}", bootstrap_seconds=owner.bootstrap_seconds,
        install_and_build_seconds=stack.install_seconds, ready_after_install_seconds=stack.ready_seconds,
        docker=stack.versions.get("docker"), compose=stack.versions.get("compose"), services=sorted(services),
        health=health, container_uids=users, scrape_targets=targets, alert_rules=len(rules), limits=limits,
        hardened=sorted(OWN_IMAGES),
        schema_revision=checks.get("schema"), worker_engine=checks.get("worker"),
        external_actions="disabled", note="clean = a project with no containers, volumes or env file before the install "
        "script ran; image layers may have come from the local build cache")


# ----------------------------------------------------------------------------- configuration validators


def test_installed_stack_configuration_passes_each_tools_own_validator(stack: Stack, evidence_note: Any) -> None:
    """Proxy and monitoring configuration, checked by the tools that read it, in the versions that are running.

    None of these tools is installed on the development host; each one is in the image of its service."""
    prom = compose("exec", "-T", "prometheus", "promtool", "check", "config", "/etc/prometheus/prometheus.yml",
                   label="promtool check config", timeout=T_QUICK)
    rules = compose("exec", "-T", "prometheus", "promtool", "check", "rules", "/etc/prometheus/alerts.yml",
                    label="promtool check rules", timeout=T_QUICK)
    found = re.search(r"SUCCESS: (\d+) rules found", rules.out + rules.err)
    assert found and int(found.group(1)) >= 1, f"promtool did not report the alert rules\n{rules.tail(600)}"
    assert "SUCCESS" in prom.out + prom.err, prom.tail(600)

    caddy = compose("exec", "-T", "edge", "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile",
                    label="caddy validate", timeout=T_QUICK)
    assert "Valid configuration" in caddy.out + caddy.err, caddy.tail(600)

    compose("exec", "-T", "otel-collector", "/otelcol-contrib", "validate", "--config=/etc/otelcol/config.yaml",
            label="otelcol validate", timeout=T_QUICK)
    # the variant that forwards traces to a backend is not what runs here; validate it in a one-off container.
    # The endpoint is a reserved name: validation does not connect to it.
    compose("run", "--rm", "-T", "--no-deps", "otel-collector", "validate", "--config=/etc/otelcol/config.yaml",
            label="otelcol validate (upstream variant)", timeout=T_QUICK,
            env={"CP_OTEL_CONFIG": "collector-upstream.yaml", "CP_OTEL_UPSTREAM_ENDPOINT": "https://otlp.invalid:4318",
                 "CP_OTEL_UPSTREAM_AUTHORIZATION": "Bearer synthetic-not-a-credential"})

    versions = {
        "promtool": (compose("exec", "-T", "prometheus", "promtool", "--version", label="promtool version", timeout=120).out
                     + "").strip().splitlines()[:1],
        "caddy": compose("exec", "-T", "edge", "caddy", "version", label="caddy version", timeout=120).out.strip().split()[:1],
    }
    evidence_note(project=PROJECT, alert_rules=int(found.group(1)), validators=["promtool check config", "promtool check rules",
                  "caddy validate", "otelcol validate (running configuration)", "otelcol validate (upstream variant)"],
                  versions=versions,
                  note="the running services had already loaded these files; this adds each tool's own strict check")


# ----------------------------------------------------------------------------- AT-24


@pytest.mark.acceptance(24)
def test_at24_restart_without_losing_data(stack: Stack, owner: Owner, seeded: Seed, evidence_note: Any) -> None:
    """Restart in place, then remove and re-create every container: accounts, sessions, facts and stored
    documents are unchanged, and the database is identical row for row."""
    before = view(owner.client)
    assert before["content"] == seeded.uploads, "a stored document does not match what was uploaded"
    assert len(before["facts"]) == seeded.facts

    # -- 1. restart every container in place
    t0 = time.monotonic()
    compose("restart", label="restart all", timeout=T_STEP)
    http_ready(T_STEP)
    settle()
    restart_seconds = round(time.monotonic() - t0, 1)
    after_restart = view(owner.client)   # the same browser session: it must still be accepted
    assert after_restart == before, f"data changed across an in-place restart: {sorted(diff(before, after_restart))}"

    # -- 2. remove the containers and networks (volumes stay) and create them again
    quiet()
    t_stop = time.monotonic()
    stop_writers()
    stop_seconds = round(time.monotonic() - t_stop, 1)
    tables_before, files_before = table_snapshot(), data_files()
    assert tables_before and sum(n for n, _ in tables_before.values()) > 0
    assert len(files_before) >= len(seeded.uploads), "the document volume does not hold the uploaded documents"

    # -- graceful shutdown: on the stop signal each of our services ends by itself, well inside its grace period,
    #    and the API and the worker finish their shutdown work first. Exit status 137 would mean the runtime had
    #    to kill the process. 143 is not a failure: uvicorn and the Next.js server complete their shutdown and
    #    then end with the signal they were sent, so the proof of a completed shutdown is the last log line.
    script("stop", windows=[], posix=[], label="stop script", timeout=T_STEP)
    states = {n: c.get("State") for n, c in ps().items()}
    assert set(states) >= LONG_RUNNING and set(states.values()) == {"exited"}, f"the stop script left something running: {states}"
    stopped = runtime_settings()
    exits = {n: stopped[n]["exit_code"] for n in ("api", "worker", "web", "converter", "edge")}
    for name, code in exits.items():
        assert stopped[name]["status"] == "exited" and not stopped[name]["oom_killed"], f"{name}: {stopped[name]}"
        assert code in (0, 143), f"{name} did not end by itself on the stop signal (exit {code}; 137 = killed)"
    last_lines = {}
    for name, event in (("api", "api.stop"), ("worker", "worker.stopped")):
        logs = compose("logs", "--no-color", "--tail", "40", name, label=f"{name} last log lines", timeout=120)
        last_lines[name] = event in (logs.out + logs.err)
        assert last_lines[name], f"{name} did not report a completed shutdown ({event}) before it ended"
    assert stop_seconds < 60, f"stopping api and worker took {stop_seconds} s"
    script("stop", windows=["-Down"], posix=["--down"], label="stop script (down)", timeout=T_STEP)
    assert ps() == {}, "containers are still present after the stop script removed them"
    assert project_volumes() == VOLUMES, "a volume disappeared with the containers"

    t0 = time.monotonic()
    compose("up", "-d", "--wait", "postgres", label="up postgres", timeout=T_STEP)
    tables_after, files_after = table_snapshot(), data_files()
    assert tables_after == tables_before, f"tables differ after re-creating the containers: {diff(tables_before, tables_after)}"
    assert files_after == files_before, f"stored files differ after re-creating the containers: {sorted(diff(files_before, files_after))}"
    start_all()
    recreate_seconds = round(time.monotonic() - t0, 1)

    after_recreate = view(owner.client)
    assert after_recreate == before, f"data changed after re-creating the containers: {sorted(diff(before, after_recreate))}"
    with login(owner) as fresh:   # the password still works too
        assert view(fresh)["content"] == seeded.uploads

    evidence_note(
        project=PROJECT, tables_compared=len(tables_before), rows_compared=sum(n for n, _ in tables_before.values()),
        files_compared=len(files_before), documents=len(seeded.uploads), facts=seeded.facts,
        restart_in_place_seconds=restart_seconds, recreate_seconds=recreate_seconds, session_survived=True,
        stop_api_and_worker_seconds=stop_seconds, exit_status_on_stop=exits, shutdown_completed=last_lines,
        stop_script=f"scripts/stop.{SCRIPT_EXT}", script_host=SCRIPT_HOST,
        note="row-for-row comparison taken with the api and worker stopped, so no background writer could change a row "
        "between the two snapshots; Redis and Temporal history are not part of the comparison (Redis is not persisted by design)")


# ----------------------------------------------------------------------------- AT-23


@pytest.mark.acceptance(23)
def test_at23_restore_backup_into_clean_database(stack: Stack, owner: Owner, seeded: Seed, evidence_note: Any) -> None:
    """Back up with the platform script, destroy every volume, restore into the brand-new empty database and
    document volume with the platform script, and compare every table and every stored file."""
    before = view(owner.client)
    assert before["content"] == seeded.uploads
    quiet()
    stop_writers()
    tables_before, files_before = table_snapshot(), data_files()
    assert sum(n for n, _ in tables_before.values()) > 0 and files_before

    # -- back up (encrypted) and check the archive
    passphrase = secrets.token_urlsafe(24)   # for this run only; never printed or recorded
    done = script("backup", windows=["-Encrypt"], posix=["--encrypt"], label="backup script", timeout=T_STEP,
                  env={"CP_BACKUP_PASSPHRASE": passphrase})
    archives = sorted(BACKUPS.glob("careerpilot-backup-*.tar.enc"))
    assert len(archives) == 1, f"expected one encrypted archive, found {[a.name for a in BACKUPS.iterdir()]}\n{done.tail(800)}"
    archive = archives[0]
    raw = archive.read_bytes()
    assert raw.startswith(b"CPBK1\n") and len(raw) > 1000, "the archive is not in the encrypted container format"
    assert owner.email.encode() not in raw and b"PGDMP" not in raw, "the archive holds readable database content"
    assert not list(BACKUPS.glob("*.partial")) and not list(BACKUPS.glob(".*.partial")), "a partial archive was left behind"
    script("backup", windows=["-Verify", str(archive)], posix=["--verify", archive.as_posix()], label="verify archive",
           timeout=T_STEP, env={"CP_BACKUP_PASSPHRASE": passphrase})
    wrong = script("backup", windows=["-Verify", str(archive)], posix=["--verify", archive.as_posix()], label="verify wrong passphrase",
                   timeout=T_STEP, env={"CP_BACKUP_PASSPHRASE": "wrong-" + secrets.token_urlsafe(16)}, check=False)
    assert wrong.code != 0, "an archive verified with the wrong passphrase"

    # -- destroy the installation's data: every volume of this project
    compose("down", "-v", "--remove-orphans", label="down -v", timeout=T_STEP)
    assert project_volumes() == set(), "volumes survived down -v"
    compose("up", "-d", "--wait", "postgres", label="up clean postgres", timeout=T_STEP)
    assert table_snapshot() == {}, "the new database is not empty"
    assert data_files() == {}, "the new document volume is not empty"

    # -- restore with the platform script (application left stopped so the comparison is exact)
    t0 = time.monotonic()
    restored = script("restore", windows=[str(archive), "-Yes", "-NoStart"], posix=[archive.as_posix(), "--yes", "--no-start"],
                      label="restore script", timeout=T_STEP, env={"CP_BACKUP_PASSPHRASE": passphrase})
    restore_seconds = round(time.monotonic() - t0, 1)
    tables_after, files_after = table_snapshot(), data_files()
    assert tables_after == tables_before, f"tables differ after the restore: {diff(tables_before, tables_after)}"
    assert files_after == files_before, f"stored files differ after the restore: {sorted(diff(files_before, files_after))}"
    report = [ln for ln in restored.out.splitlines() if ln.lstrip().startswith("{") and '"ok"' in ln]
    assert report and json.loads(report[-1])["ok"] is True, f"the restore tool did not report a verified restore\n{restored.tail(800)}"

    # -- the restored installation works: same account, same session, same documents (they decrypt), new uploads work
    script("start", windows=[], posix=[], label="start script", timeout=T_STEP)
    settle()
    after = view(owner.client)
    assert after == before, f"the restored installation differs: {sorted(diff(before, after))}"
    with login(owner) as fresh:
        assert view(fresh)["content"] == seeded.uploads
    extra = owner.post("/api/profile/documents", files={"file": ("after-restore.txt", b"Synthetic note written after the restore.\n", "text/plain")},
                       data={"kind": "other", "extract": "false"})
    assert extra.status_code == 201, f"the restored document volume is not writable: HTTP {extra.status_code} {extra.text[:200]}"
    owner.client.request("DELETE", f"/api/profile/documents/{extra.json()['document']['id']}", headers={"x-csrf-token": owner.csrf})

    tool = json.loads(report[-1])
    evidence_note(
        project=PROJECT, backup_script=f"scripts/backup.{SCRIPT_EXT}", restore_script=f"scripts/restore.{SCRIPT_EXT}", script_host=SCRIPT_HOST,
        archive_bytes=len(raw), encrypted=True, tables_compared=len(tables_before),
        rows_compared=sum(n for n, _ in tables_before.values()), files_compared=len(files_before),
        restore_seconds=restore_seconds, tool_report={k: tool.get(k) for k in (
            "tables_compared", "rows_expected", "rows_restored", "files_compared", "content_checksums_compared")},
        note="clean database = every volume of the project removed and a new empty PostgreSQL initialised before the "
        "restore; the comparison is this test's own row checksums, independent of the manifest the tool verifies against")


# ----------------------------------------------------------------------------- AT-06 (the part that needs LibreOffice)


@pytest.mark.acceptance(6)
def test_at06_installed_stack_renders_the_docx_and_compares_it_with_the_pdf(stack: Stack, owner: Owner, seeded: Seed,
                                                                             evidence_note: Any) -> None:
    """The development host has no LibreOffice, so there test 06 records "DOCX was not rendered". In the installed
    stack the DOCX export is converted by the sandboxed converter and its pages are compared with the PDF export.

    Runs last, on the installation that test 23 restored from its backup."""
    from tests.fixtures import synthetic

    http_ready(T_STEP)
    facts = owner.client.get("/api/profile/facts")
    assert facts.status_code == 200, facts.text[:300]
    ids = [f["id"] for f in facts.json() if f["status"] in ("unverified", "needs_review")]
    if ids:   # the candidate reviews the extracted facts, verifies them and approves disclosure
        r = owner.post("/api/profile/facts/verify", json={"fact_ids": ids, "disclosure_approved": True})
        assert r.status_code == 200, f"verifying the facts failed: HTTP {r.status_code} {r.text[:300]}"
    imported = owner.post("/api/jobs/import/text", json={"description": synthetic.JD_CLOUD_OPS_HEAD})
    assert imported.status_code == 201, f"importing the job description failed: HTTP {imported.status_code} {imported.text[:300]}"
    job_id = imported.json()["items"][0]["job_id"]

    rendered: dict[str, Any] = {}
    for variant, length, pages_allowed in (("custom_jd", "one_page", 1), ("custom_jd", "two_page", 2),
                                           ("cloud_ops_head", "executive", None)):
        body = {"variant_key": variant, "length": length, **({"job_id": job_id} if variant == "custom_jd" else {})}
        r = owner.post("/api/studio/resumes", json=body)
        assert r.status_code == 201, f"generating the {length} resume failed: HTTP {r.status_code} {r.text[:400]}"
        rev = r.json()["revision"]
        rep = rev["ats_report"]
        assert rep["converter"] == "used", f"{length}: the converter was not used ({rep['visual']})"
        visual = rep["visual"]
        assert visual["docx_rendered"] is True
        assert rep["status"] == "ok" and rep["problems"] == [], f"{length}: the export was blocked: {rep['problems']}"
        assert visual["docx_render_problems"] == []
        assert visual["rendered_text_similarity"] >= 0.9
        assert visual["docx_pages"] >= 1 and visual["pdf_pages"] >= 1
        if pages_allowed is not None:
            assert visual["docx_pages"] <= pages_allowed and visual["pdf_pages"] <= pages_allowed
        assert rep["fields_ok_docx"] == rep["fields_ok_pdf"] == rep["fields_total"] >= 10
        for key in ("docx_document_id", "pdf_document_id"):   # both files were stored and download
            dl = owner.client.get(f"/api/profile/documents/{rev[key]}/download")
            assert dl.status_code == 200 and len(dl.content) > 2000, f"{length}: {key} does not download"
        rendered[f"{variant}/{length}"] = {"docx_pages": visual["docx_pages"], "pdf_pages": visual["pdf_pages"],
                                           "rendered_text_similarity": visual["rendered_text_similarity"],
                                           "fields": rep["fields_total"], "filename": rev.get("filename_base")}
    evidence_note(project=PROJECT, converter="LibreOffice in the converter container (isolated network, no route out)",
                  rendered=rendered,
                  note="the DOCX export was converted to PDF by the sandboxed converter; page count, layout problems and "
                  "the text of the converted pages were compared with the PDF export")


# ----------------------------------------------------------------------------- OCR in the installed stack


def _certificate_png(lines: list[str]) -> bytes:
    """A synthetic certificate as a picture: the text exists only as pixels."""
    import pymupdf as fitz

    doc = fitz.open()
    page = doc.new_page(width=640, height=60 + 44 * len(lines))
    for i, line in enumerate(lines):
        page.insert_text((36, 60 + 44 * i), line, fontsize=22)
    data = page.get_pixmap(dpi=150).tobytes("png")
    doc.close()
    return data


def _scanned_pdf(png: bytes) -> bytes:
    """A one-page PDF that holds only the picture, like a scan: no selectable text."""
    import pymupdf as fitz

    doc = fitz.open()
    page = doc.new_page(width=640, height=300)
    page.insert_image(page.rect, stream=png)
    data = doc.tobytes()
    doc.close()
    return data


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def test_installed_stack_reads_text_from_an_image_and_a_scanned_page(stack: Stack, owner: Owner, seeded: Seed,
                                                                     evidence_note: Any) -> None:
    """Tesseract ships in the API image (it is not installed on the development host, where an image is stored
    with a warning and no text). An uploaded picture of a certificate and a scanned PDF page become searchable
    page text marked as read by OCR, traceable to their page."""
    http_ready(T_STEP)
    lines = ["CERTIFICATE OF ACHIEVEMENT", "Aarav Deshmukh", "Azure Solutions Architect Expert",
             "Issued 14 March 2023 by Meridian Learning"]
    expected = _words(" ".join(lines))
    png = _certificate_png(lines)
    letter = ["EXPERIENCE LETTER", "Aarav Deshmukh worked with Kestrel Infotech", "as Cloud Operations Manager",
              "from June 2016 to August 2019"]
    scanned = _scanned_pdf(_certificate_png(letter))
    expected_scan = _words(" ".join(letter))

    results: dict[str, Any] = {}
    for label, name, mime, content, kind, want in (
        ("image", "azure-certificate.png", "image/png", png, "certificate", expected),
        ("scanned_pdf", "experience-letter-scan.pdf", "application/pdf", scanned, "letter", expected_scan),
    ):
        r = owner.post("/api/profile/documents", files={"file": (name, content, mime)}, data={"kind": kind, "extract": "false"})
        assert r.status_code == 201, f"upload of {name} failed: HTTP {r.status_code} {r.text[:300]}"
        doc_id = r.json()["document"]["id"]
        detail = owner.client.get(f"/api/profile/documents/{doc_id}")
        assert detail.status_code == 200, detail.text[:300]
        body = detail.json()
        pages = body["pages"]
        assert len(pages) == 1 and pages[0]["page_no"] == 1
        assert pages[0]["ocr"] is True, f"{label}: the page is not marked as read by OCR ({body['document'].get('meta')})"
        got = _words(pages[0]["text"])
        ratio = len(want & got) / len(want)
        assert ratio >= 0.85, f"{label}: only {ratio:.0%} of the words were recognised: missing {sorted(want - got)}"
        assert (body["document"].get("meta") or {}).get("warnings") == [], f"{label}: {body['document'].get('meta')}"
        results[label] = {"words_expected": len(want), "words_recognised": len(want & got), "ratio": round(ratio, 3),
                          "missing": sorted(want - got)}
    version = compose("exec", "-T", "api", "tesseract", "--version", label="tesseract version", timeout=120, check=False)
    evidence_note(project=PROJECT, engine=(version.out + version.err).strip().splitlines()[0] if (version.out + version.err).strip() else "unknown",
                  results=results, language="eng",
                  note="synthetic text rendered to pixels by the test; recognition of clean rendered text says nothing "
                  "about photographs or poor scans")


# ----------------------------------------------------------------------------- upgrade and rollback


def test_upgrade_and_rollback_scripts_keep_the_data(stack: Stack, owner: Owner, seeded: Seed, evidence_note: Any) -> None:
    """The documented upgrade path and the way back, with the platform's upgrade script.

    The "new version" is the same source built as another version (CP_VERSION is changed in the env file, which
    changes the image references and the version label baked into the images), so every application container is
    re-created from a different image and the migration step runs again. It cannot show a schema change being
    rolled back: for that the documented way back is the pre-upgrade backup, which this test checks was taken."""
    before = view(owner.client)   # the earlier tests of this module may have added documents of their own
    assert seeded.uploads.items() <= before["content"].items(), "a seeded document is missing or changed before the upgrade"
    old = images_in_use()
    assert all(old[n][1] == f"{PROJECT}-{n}:optest" for n in OWN_IMAGES), {n: old[n][1] for n in OWN_IMAGES}
    old_content = {n: image_content(old[n][0]) for n in OWN_IMAGES}
    assert all(old_content.values())
    old_ops = image_field(f"{PROJECT}-ops:optest")
    assert old_ops, "the operations image of the running version is missing"
    archives_before = set(BACKUPS.glob("careerpilot-backup-*"))
    original_env = ENV_FILE.read_text(encoding="utf-8")
    next_version = "optest-next"
    passphrase = secrets.token_urlsafe(24)   # for this run only; never printed or recorded
    built: dict[str, str] = {}
    try:
        ENV_FILE.write_text(render_env(original_env, {"CP_VERSION": next_version}), encoding="utf-8", newline="\n")

        # -- upgrade: backup first, keep the running images, build, re-create, wait until ready
        t0 = time.monotonic()
        done = script("upgrade", windows=["-Yes"], posix=["--yes"], label="upgrade script", timeout=T_INSTALL,
                      env={"CP_BACKUP_PASSPHRASE": passphrase})
        upgrade_seconds = round(time.monotonic() - t0, 1)
        settle()
        assert passphrase not in done.out + done.err
        new = images_in_use()
        built = {n: new[n][0] for n in OWN_IMAGES}
        built["ops"] = image_field(f"{PROJECT}-ops:{next_version}")

        archives = sorted(set(BACKUPS.glob("careerpilot-backup-*")) - archives_before)
        assert len(archives) == 1 and archives[0].name.endswith(".tar.enc"), \
            f"expected one encrypted pre-upgrade archive, found {[a.name for a in archives]}\n{done.tail(800)}"
        archive = archives[0]
        script("backup", windows=["-Verify", str(archive)], posix=["--verify", archive.as_posix()], label="verify pre-upgrade archive",
               timeout=T_STEP, env={"CP_BACKUP_PASSPHRASE": passphrase})

        kept = {n: image_field(f"{PROJECT}-{n}:rollback") for n in (*OWN_IMAGES, "ops")}
        for n in OWN_IMAGES:
            assert kept[n] == old[n][0], f"the image kept for a rollback of {n} is not the one that was running"
        assert kept["ops"] == old_ops, "the operations image of the running version was not kept for a rollback"

        for n in OWN_IMAGES:
            assert new[n][1] == f"{PROJECT}-{n}:{next_version}", f"{n} still runs {new[n][1]}"
        changed = sorted(n for n in OWN_IMAGES if image_content(new[n][0]) != old_content[n])
        assert {"api", "worker", "web"} <= set(changed), f"the upgrade did not put new images in place: changed {changed}"
        label = "{{index .Config.Labels \"org.opencontainers.image.version\"}}"
        assert image_field(f"{PROJECT}-api:{next_version}", label) == next_version
        migrate = ps().get("migrate", {})
        assert migrate.get("State") == "exited" and int(migrate.get("ExitCode", 1)) == 0, f"the migration step: {migrate.get('State')}/{migrate.get('ExitCode')}"
        after_upgrade = view(owner.client)   # the same browser session
        assert after_upgrade == before, f"data changed across the upgrade: {sorted(diff(before, after_upgrade))}"

        # -- rollback: the previous images are put back and run again
        t0 = time.monotonic()
        script("upgrade", windows=["-Rollback"], posix=["--rollback"], label="upgrade script (rollback)", timeout=T_STEP)
        rollback_seconds = round(time.monotonic() - t0, 1)
        settle()
        back = images_in_use()
        for n in OWN_IMAGES:
            assert image_content(back[n][0]) == old_content[n], f"after the rollback {n} does not run the previous image"
        assert image_field(f"{PROJECT}-api:{next_version}", label) == "optest", "the version tag was not pointed back at the previous image"
        after_rollback = view(owner.client)
        assert after_rollback == before, f"data changed across the rollback: {sorted(diff(before, after_rollback))}"
        with login(owner) as fresh:
            assert view(fresh)["content"] == before["content"]
    finally:
        # back to the configuration the module started with, so that nothing runs from this test's images any more
        ENV_FILE.write_text(original_env, encoding="utf-8", newline="\n")
        script("start", windows=[], posix=[], label="start script (original version)", timeout=T_STEP, check=False)
        # then only this test's own tags and the images it built are removed; the cached ":optest" images stay
        for n in (*OWN_IMAGES, "ops"):
            for tag in (next_version, "rollback"):
                run(["docker", "image", "rm", f"{PROJECT}-{n}:{tag}"], label=f"untag {n} {tag}", timeout=300, check=False)
        keep = {old[n][0] for n in OWN_IMAGES} | {old_ops}
        for n, image in built.items():
            if image and image not in keep:
                run(["docker", "image", "rm", image], label=f"remove built image {n}", timeout=300, check=False)
    settle()
    assert view(owner.client) == before, "the installation differs after returning to the original version"

    evidence_note(
        project=PROJECT, upgrade_script=f"scripts/upgrade.{SCRIPT_EXT}", script_host=SCRIPT_HOST,
        upgrade_seconds=upgrade_seconds, rollback_seconds=rollback_seconds, images_replaced=changed,
        pre_upgrade_archive_bytes=archive.stat().st_size if archive.exists() else None, pre_upgrade_archive_encrypted=True,
        session_survived=True, documents=len(before["content"]), facts=len(before["facts"]),
        note="the new version is the same source built under another version label: container replacement, the repeated "
        "migration step, the pre-upgrade backup and the rollback tags are exercised; a schema-changing upgrade and its "
        "rollback through the backup are not")


# ----------------------------------------------------------------------------- TLS at the edge


def test_tls_overlay_serves_https_with_secure_cookies(stack: Stack, owner: Owner, seeded: Seed, evidence_note: Any) -> None:
    """The TLS overlay (compose.tls.yml), switched on the documented way: CP_SITE_ADDRESS names the host and the
    platform's start script adds the overlay.

    No public host or certificate authority is available here, so the site is ``localhost`` and the proxy issues
    the certificate from its own local authority. Everything except the public issuance is the shipped
    configuration: TLS ends at the edge, plain HTTP is redirected, cookies are marked Secure, HSTS is sent and the
    cross-origin check follows the HTTPS address."""
    import httpx

    if not port_free(HTTPS_PORT):
        pytest.skip(f"host port {HTTPS_PORT} is in use; set CP_OPTEST_HTTPS_PORT")
    before = view(owner.client)
    original_env = ENV_FILE.read_text(encoding="utf-8")
    secure = f"https://localhost:{HTTPS_PORT}"
    ca_file = WORK / "edge-local-authority.crt"
    try:
        ENV_FILE.write_text(render_env(original_env, {
            "CP_SITE_ADDRESS": "localhost", "CP_PUBLIC_URL": secure, "CP_COOKIE_SECURE": "true",
            "CP_HTTPS_BIND": f"127.0.0.1:{HTTPS_PORT}"}), encoding="utf-8", newline="\n")
        # the scripts' own readiness wait trusts public authorities only, so it is skipped and done here instead
        script("start", windows=["-NoWait"], posix=["--no-wait"], label="start script (TLS)", timeout=T_STEP)
        edge = images_in_use()   # the overlay was applied if the edge now publishes 443
        assert "edge" in edge
        published = compose("-f", str(TLS_FILE), "port", "edge", "443", label="edge port 443", timeout=120).out.strip()
        assert published.endswith(f":{HTTPS_PORT}"), f"the edge does not publish HTTPS where configured: {published!r}"

        # -- the proxy's local authority, read from its own volume, is the only trust anchor used below
        deadline, pem = time.monotonic() + 180, ""
        while time.monotonic() < deadline and "BEGIN CERTIFICATE" not in pem:
            got = compose("-f", str(TLS_FILE), "exec", "-T", "edge", "cat", "/data/caddy/pki/authorities/local/root.crt",
                          label="edge local authority", timeout=120, check=False)
            pem = got.out if got.code == 0 else ""
            if "BEGIN CERTIFICATE" not in pem:
                time.sleep(4)
        assert "BEGIN CERTIFICATE" in pem, "the edge did not create its local certificate authority"
        ca_file.write_text(pem, encoding="ascii", newline="\n")
        trust = ssl.create_default_context(cafile=str(ca_file))

        ready_deadline, last = time.monotonic() + T_STEP, "no answer"
        t0 = time.monotonic()
        while True:
            try:
                r = httpx.get(f"{secure}/readyz", timeout=10, verify=trust)
                last = f"HTTP {r.status_code}"
                if r.status_code == 200:
                    break
            except httpx.HTTPError as e:
                last = f"{type(e).__name__}: {str(e)[:120]}"
            assert time.monotonic() < ready_deadline, f"the application was not ready over HTTPS: {last}"
            time.sleep(4)
        ready_seconds = round(time.monotonic() - t0, 1)
        settle()

        # -- the certificate: verified against that authority for the name localhost
        with socket.create_connection(("127.0.0.1", HTTPS_PORT), timeout=15) as sock, \
                trust.wrap_socket(sock, server_hostname="localhost") as tls:
            protocol, cert = tls.version(), tls.getpeercert()
        assert protocol in ("TLSv1.2", "TLSv1.3"), protocol
        names = [v for k, v in cert.get("subjectAltName", ()) if k == "DNS"]
        assert "localhost" in names, f"certificate names: {names}"
        issuer = " ".join(v for part in cert.get("issuer", ()) for _k, v in part)
        with pytest.raises(httpx.ConnectError):   # and nothing else vouches for it: it is not a public certificate
            httpx.get(f"{secure}/readyz", timeout=10)

        # -- plain HTTP is redirected, never served
        plain = httpx.get(f"http://localhost:{HTTP_PORT}/api/auth/me", timeout=15, follow_redirects=False)
        assert plain.status_code in (301, 302, 307, 308) and plain.headers.get("location", "").startswith("https://localhost"), \
            f"plain HTTP answered {plain.status_code} {plain.headers.get('location')!r}"

        with httpx.Client(base_url=secure, timeout=120, verify=trust, follow_redirects=False) as c:
            home = c.get("/", follow_redirects=True)
            assert home.status_code == 200 and "text/html" in home.headers.get("content-type", "")
            r = c.post("/api/auth/login", json={"email": owner.email, "password": owner.password})
            assert r.status_code == 200, f"sign-in over HTTPS failed: HTTP {r.status_code} {r.text[:200]}"
            cookies = [v.lower() for v in r.headers.get_list("set-cookie")]
            assert cookies and all("secure" in v and "httponly" in v for v in cookies), "a session cookie is not Secure and HttpOnly"
            assert "max-age=" in r.headers.get("strict-transport-security", ""), "no Strict-Transport-Security header"
            csrf = r.json()["csrf_token"]
            assert view(c) == before, "the installation shows different data over HTTPS"
            me = c.get("/api/auth/me").json()
            # the cross-origin check follows the configured address: the HTTPS origin is accepted, the old one refused
            note = {"file": ("tls-note.txt", b"Synthetic note written over HTTPS.\n", "text/plain")}
            refused = c.post("/api/profile/documents", files=note, data={"kind": "other", "extract": "false"},
                             headers={"x-csrf-token": csrf, "origin": BASE})
            assert refused.status_code == 403, f"a request from the plain-HTTP origin was accepted: HTTP {refused.status_code}"
            made = c.post("/api/profile/documents", files=note, data={"kind": "other", "extract": "false"},
                          headers={"x-csrf-token": csrf, "origin": secure})
            assert made.status_code == 201, f"an upload over HTTPS failed: HTTP {made.status_code} {made.text[:200]}"
            gone = c.request("DELETE", f"/api/profile/documents/{made.json()['document']['id']}",
                             headers={"x-csrf-token": csrf, "origin": secure})
            assert gone.status_code in (200, 204), f"HTTP {gone.status_code}"
            assert me["environment"]["external_actions"] == "disabled"
    finally:
        # back to the plain-HTTP configuration the other tests of this module use
        ENV_FILE.write_text(original_env, encoding="utf-8", newline="\n")
        ca_file.unlink(missing_ok=True)
        script("start", windows=[], posix=[], label="start script (back to HTTP)", timeout=T_STEP, check=False)
    settle()
    assert view(owner.client) == before, "the installation differs after switching TLS on and off"

    evidence_note(
        project=PROJECT, overlay="infrastructure/docker/compose.tls.yml", start_script=f"scripts/start.{SCRIPT_EXT}",
        script_host=SCRIPT_HOST, site="localhost", protocol=protocol, certificate_names=names, certificate_issuer=issuer,
        ready_over_https_seconds=ready_seconds, http_redirect_status=plain.status_code, cookies_secure=True, hsts=True,
        note="the certificate comes from the proxy's own local authority, which this test reads from the proxy and uses "
        "as its only trust anchor; issuance by a public authority (ACME, ports 80/443 reachable from the internet) "
        "was not exercised")
