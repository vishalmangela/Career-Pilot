"""Checks on the project's own records: the specification, the backlog, what is pinned and what is claimed.

These tests read files of the repository and ask git which files it tracks. Nothing is started and nothing is
sent anywhere. They exist because each of these records had, or could have, drifted without any other test
noticing: an edited specification, a requirement pointing at a file that was renamed, a dependency left as a
range, a workflow that installs from a lockfile that was never committed, a release stage above the evidence.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = "CareerPilot-Claude-Code-Master-Prompt.md"
# The owner's specification as it was saved on 2026-12-24 (line endings normalised). Its wording is not ours to
# edit; a deliberate change by the owner comes with a new fingerprint here.
SPEC_SHA256 = "c697356b1f4bce5843fcffb726c7db5b7cab45c9f0b2056fa426959579898068"
LABELS = {"mock", "sandbox", "local", "live"}
STAGES = ["DEVELOPMENT_ONLY", "FUNCTIONAL_LOCAL_BUILD", "STAGING_READY", "PRODUCTION_CANDIDATE", "PRODUCTION_VERIFIED"]
HAND_KEPT = ["CLAUDE.md", "PROGRESS.md", "ARCHITECTURE.md", "IMPLEMENTATION_PLAN.md", "DECISIONS.md", "SECURITY.md",
             "DEPLOYMENT.md", "README.md"]
GENERATED = ["REQUIREMENTS.md", "TASKS.md", "TEST_RESULTS.md", "BLOCKERS.md", "CHANGELOG.md"]
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")

pytestmark = pytest.mark.evidence("local")


def text(path: str) -> str:
    return (ROOT / path).read_bytes().decode("utf-8").replace("\r\n", "\n")


def tracked() -> set[str]:
    done = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0 and done.stdout, f"git could not list the tracked files: {done.stderr[:200]}"
    return set(done.stdout.split("\n")) - {""}


def gen_docs() -> Any:
    spec = importlib.util.spec_from_file_location("cp_gen_docs", ROOT / "scripts" / "gen_docs.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def backlog() -> dict[str, Any]:
    return yaml.safe_load(text("backlog/backlog.yaml"))


# ----------------------------------------------------------------------------- the specification and how to resume


def test_resume_instructions_point_at_the_unchanged_specification() -> None:
    claude = text("CLAUDE.md")
    assert len(claude.splitlines()) <= 80, "CLAUDE.md is meant to be concise resume instructions"
    for target in (SPEC, "PROGRESS.md", "BLOCKERS.md"):
        assert target in claude, f"CLAUDE.md does not point to {target}"
        assert (ROOT / target).is_file(), f"{target} is missing"
    spec = text(SPEC)
    assert hashlib.sha256(spec.encode("utf-8")).hexdigest() == SPEC_SHA256, \
        "the specification's wording changed; deviations belong in DECISIONS.md, not in the specification"
    numbered = re.findall(r"^(\d\d) \S", spec, re.M)
    assert [int(n) for n in numbered] == list(range(1, 56)), "the specification lists acceptance tests 01-55"


# ----------------------------------------------------------------------------- one backlog, every status view


def test_backlog_maps_every_requirement_and_numbered_test() -> None:
    gd = gen_docs()
    assert gd.problems() == [], "the backlog points at code, tests or requirements that do not exist"
    data = backlog()
    reqs = data["requirements"]
    ids = [r["id"] for r in reqs]
    assert len(ids) == len(set(ids)) and len(ids) >= 80
    sections = {int(r["section"]) for r in reqs}
    assert sections == set(range(1, 11)), f"requirements cover specification sections {sorted(sections)}, expected 1-10"
    for r in reqs:
        assert r.get("title") and r.get("module"), f"{r['id']} has no title or owner module"
        assert r.get("code"), f"{r['id']} is not mapped to any code or document"
        assert r["status"] in ("PENDING", "IN_PROGRESS", "IMPLEMENTED", "BLOCKED"), r["id"]
        used = {x.strip() for x in str(r.get("evidence") or "").split(",") if x.strip()}
        assert used <= LABELS, f"{r['id']} uses evidence label(s) {sorted(used - LABELS)}"

    ev = gd.Evidence()
    tests = {int(t["number"]): t for t in data["tests"]}
    assert set(tests) == set(range(1, 56))
    unlinked = [n for n, t in sorted(tests.items()) if not gd.test_keys(t, ev)]
    assert not unlinked, f"numbered acceptance tests with no automated test behind them: {unlinked}"
    for t in tests.values():
        assert t.get("title") and t.get("module"), f"acceptance test {t['number']} has no title or owner module"

    # the views are produced from that one backlog: every requirement and every numbered test appears in them
    docs = gd.build()
    assert set(docs) == set(GENERATED)
    for name, body in docs.items():
        assert body.startswith(gd.HEADER), f"{name} is not marked as generated"
        assert text(name).startswith(gd.HEADER), f"the committed {name} was not written by the generator"
    for rid in ids:
        assert f"| {rid} |" in docs["REQUIREMENTS.md"], f"{rid} is missing from REQUIREMENTS.md"
    for n in range(1, 56):
        assert f"AT-{n:02d}" in docs["TEST_RESULTS.md"], f"AT-{n:02d} is missing from TEST_RESULTS.md"
    declared = {b["id"] for b in data["blockers"]}
    for bid in declared:
        assert bid in docs["BLOCKERS.md"], f"{bid} is missing from BLOCKERS.md"
    for name in HAND_KEPT:
        assert (ROOT / name).is_file() and len(text(name)) > 400, f"{name} is missing or empty"


# ----------------------------------------------------------------------------- pinned dependencies, tracked lockfiles


def test_dependencies_are_locked_and_images_are_pinned() -> None:
    files = tracked()

    # -- Python: one lockfile for the workspace; every declared dependency is in it; installs never re-resolve
    assert "uv.lock" in files
    locked = {p["name"].lower().replace("_", "-") for p in tomllib.loads(text("uv.lock"))["package"]}
    for manifest in sorted(f for f in files if f.endswith("pyproject.toml")):
        project = tomllib.loads(text(manifest))
        declared = list(project.get("project", {}).get("dependencies", []))
        for group in (project.get("project", {}).get("optional-dependencies") or {}).values():
            declared += group
        for group in (project.get("dependency-groups") or {}).values():
            declared += [d for d in group if isinstance(d, str)]
        for dep in declared:
            name = re.split(r"[\s\[<>=!~;]", dep, maxsplit=1)[0].lower().replace("_", "-")
            assert name in locked, f"{manifest}: {dep!r} is not in uv.lock"
    for dockerfile in sorted(f for f in files if Path(f).name.startswith("Dockerfile")):
        for line in text(dockerfile).splitlines():
            if "uv sync" in line:
                assert "--frozen" in line or "--locked" in line, f"{dockerfile}: {line.strip()!r} would re-resolve"
            assert "npm install" not in line, f"{dockerfile}: use npm ci, which installs exactly the lockfile"

    # -- Node: exact versions and a tracked lockfile next to every package.json
    manifests = sorted(f for f in files if Path(f).name == "package.json")
    assert {"apps/web/package.json", "apps/desktop/package.json", "tests/e2e/package.json"} <= set(manifests)
    for manifest in manifests:
        lock = str(Path(manifest).with_name("package-lock.json").as_posix())
        assert lock in files, f"{manifest} has no committed package-lock.json"
        pkg = json.loads(text(manifest))
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            for name, version in (pkg.get(section) or {}).items():
                assert re.fullmatch(r"\d+\.\d+\.\d+(-[\w.]+)?", version), f"{manifest}: {name} is a range ({version})"

    # -- container images: third-party images by digest, in Compose, Kubernetes, Helm values and Dockerfiles
    for compose in sorted(f for f in files if re.fullmatch(r"infrastructure/docker/compose[\w.]*\.yml", f)):
        for name, service in (yaml.safe_load(text(compose)).get("services") or {}).items():
            image = service.get("image")
            if image and "build" not in service and not image.startswith("${"):
                assert DIGEST.search(image), f"{compose}: service {name} uses {image} without a digest"
    for manifest in sorted(f for f in files if f.startswith(("infrastructure/kubernetes/", "infrastructure/helm/"))
                           and f.endswith((".yaml", ".yml")) and "/templates/" not in f):
        for image in re.findall(r"^\s*image:\s*([\w./-]+:[\w.@:-]+)\s*$", text(manifest), re.M):
            if not image.split("/")[-1].startswith("careerpilot-"):
                assert DIGEST.search(image), f"{manifest}: {image} has no digest"
    for dockerfile in sorted(f for f in files if Path(f).name.startswith("Dockerfile")):
        body = text(dockerfile)
        defaults = dict(re.findall(r"^ARG (\w+_IMAGE)=(\S+)", body, re.M))
        stages = set(re.findall(r"^FROM \S+ AS (\w+)", body, re.M | re.I))
        for base in re.findall(r"^FROM (\S+)", body, re.M):
            variable = re.fullmatch(r"\$\{(\w+)\}", base)
            resolved = defaults.get(variable.group(1), "") if variable else base
            assert base in stages or DIGEST.search(resolved), f"{dockerfile}: base image {base} is not pinned by digest"

    # -- workflows: actions by commit; `npm ci` only where a lockfile is committed
    for workflow in sorted(f for f in files if f.startswith(".github/workflows/")):
        body = text(workflow)
        for action in re.findall(r"uses:\s*(\S+)", body):
            assert action.startswith("./") or re.search(r"@[0-9a-f]{40}$", action), f"{workflow}: {action} is not pinned to a commit"
        parsed = yaml.safe_load(body)
        top = ((parsed.get("defaults") or {}).get("run") or {}).get("working-directory")
        for job in (parsed.get("jobs") or {}).values():
            default = ((job.get("defaults") or {}).get("run") or {}).get("working-directory") or top or "."
            for step in job.get("steps") or []:
                run = str(step.get("run") or "")
                where = str(step.get("working-directory") or default)
                if "${{" in where:
                    continue  # a matrix of directories; that job checks for the lockfile itself
                for line in run.splitlines():
                    if re.search(r"\bnpm ci\b", line):
                        prefix = re.search(r"--prefix (\S+)", line)
                        folder = prefix.group(1) if prefix else where
                        lock = "package-lock.json" if folder == "." else f"{folder}/package-lock.json"
                        assert lock in files, f"{workflow}: `npm ci` in {folder} needs a committed package-lock.json"

    # -- Rust: the companion's crates are locked, from the public registry only, each with its checksum, and
    #    the installer is built from that lockfile. (That cargo accepts the lockfile for Cargo.toml as it stands
    #    is checked where cargo is available: tests/unit/test_packaging_render.py.)
    assert "apps/desktop/src-tauri/Cargo.lock" in files, "the companion's Cargo.lock is not committed"
    cargo = tomllib.loads(text("apps/desktop/src-tauri/Cargo.toml"))
    locked = tomllib.loads(text("apps/desktop/src-tauri/Cargo.lock"))["package"]
    own = [p for p in locked if p["name"] == cargo["package"]["name"]]
    assert len(own) == 1 and own[0]["version"] == cargo["package"]["version"], "Cargo.lock belongs to another crate or version"
    declared = set(cargo.get("dependencies", {})) | set(cargo.get("build-dependencies", {}))
    for target in (cargo.get("target") or {}).values():
        declared |= set(target.get("dependencies", {}))
    direct = {d.split(" ")[0] for d in own[0].get("dependencies", [])}
    assert declared == direct, f"Cargo.toml and Cargo.lock name different direct dependencies: {sorted(declared ^ direct)}"
    for package in locked:
        if package is not own[0]:
            where = f"Cargo.lock: {package['name']} {package['version']}"
            assert package.get("source") == "registry+https://github.com/rust-lang/crates.io-index", f"{where} is not from crates.io"
            assert re.fullmatch(r"[0-9a-f]{64}", package.get("checksum", "")), f"{where} has no checksum"
    builds = [line.strip() for line in text(".github/workflows/desktop.yml").splitlines()
              if "tauri build" in line and not line.strip().startswith("#")]
    assert builds and all("--locked" in b for b in builds), f"the installer must be built from the lockfile: {builds}"


def test_installer_workflow_installs_the_toolchain_its_build_uses() -> None:
    """Regression: the companion's build runs the web app's Vite build, but the workflow installed only the
    companion's own dependencies, from a lockfile that did not exist. It would have failed on its first run."""
    conf = json.loads(text("apps/desktop/src-tauri/tauri.conf.json"))
    before = conf["build"]["beforeBuildCommand"]
    assert "--prefix ../web" in before, "this test assumes the panel is built with the web app's toolchain"
    steps = yaml.safe_load(text(".github/workflows/desktop.yml"))["jobs"]["windows-installer"]["steps"]
    order = [(str(s.get("working-directory") or ""), str(s.get("run") or "")) for s in steps]
    installs = [i for i, (where, run) in enumerate(order) if "npm ci" in run and where in ("apps/desktop", "apps/web")]
    build = next(i for i, (_where, run) in enumerate(order) if "tauri build" in run)
    assert {order[i][0] for i in installs} == {"apps/desktop", "apps/web"}, "both dependency sets must be installed"
    assert max(installs) < build, "dependencies are installed before the installer is built"


def test_the_lint_step_of_the_workflow_passes_here() -> None:
    """The workflow lints the whole repository; a narrower local command once hid a finding it would have failed on."""
    command = "ruff check ."
    for path in (".github/workflows/ci.yml", "Makefile", "PROGRESS.md"):
        assert re.search(rf"{re.escape(command)}\s*$", text(path), re.M), f"{path} does not lint the whole repository"
    done = subprocess.run([sys.executable, "-m", *command.split()], cwd=ROOT, capture_output=True, text=True,
                          timeout=120, check=False)
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-500:]


def test_no_runtime_or_secret_file_is_tracked() -> None:
    """Regression: a development server's lock file (with a local path and a process id) had been committed."""
    bad = []
    for f in tracked():
        parts = f.split("/")
        name = parts[-1]
        if {"node_modules", "__pycache__", ".vite", ".next", ".cache", "dist", "target"} & set(parts[:-1]):
            bad.append(f)
        elif parts[0] in ("data", "backups"):
            bad.append(f)
        elif name.startswith(".env") and name != ".env.example":
            bad.append(f)
        elif name.endswith((".pyc", ".pem", ".key", ".pfx", ".p12", ".tar.enc")):
            bad.append(f)
    assert not bad, f"tracked files that should not be in the repository: {sorted(bad)[:10]}"


# ----------------------------------------------------------------------------- evidence labels and assertions


def _acceptance_functions() -> list[tuple[str, int, ast.AST, list[str]]]:
    """(node id, acceptance number, function, evidence labels on the function) for every marked pytest test."""
    found = []
    for path in sorted((ROOT / "tests").rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            number, labels = None, []
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and ast.unparse(dec.func) == "pytest.mark.acceptance":
                    number = int(ast.literal_eval(dec.args[0]))
                if isinstance(dec, ast.Call) and ast.unparse(dec.func) == "pytest.mark.evidence":
                    labels.append(str(ast.literal_eval(dec.args[0])))
            if number is not None:
                found.append((f"{path.relative_to(ROOT).as_posix()}::{node.name}", number, node, labels))
    return found


def test_numbered_tests_assert_and_evidence_is_labelled() -> None:
    functions = _acceptance_functions()
    assert len(functions) >= 50
    for nodeid, _number, fn, labels in functions:
        asserts = [n for n in ast.walk(fn) if isinstance(n, ast.Assert)]
        raises = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and ast.unparse(n.func) == "pytest.raises"]
        assert asserts or raises, f"{nodeid} contains no assertion"
        assert set(labels) <= LABELS, f"{nodeid} uses an unknown evidence label: {labels}"

    # every label written anywhere in the test sources is one of the four, and none claims a live run:
    # the harness refuses to start with live external actions, so a `live` label could only be a mistake
    used: set[str] = set()
    for path in sorted((ROOT / "tests").rglob("*.py")):
        if path.resolve() == Path(__file__).resolve():
            continue
        used |= set(re.findall(r"mark\.evidence\(\s*[\"'](\w+)[\"']\s*\)", path.read_text(encoding="utf-8")))
    assert used <= LABELS, f"unknown evidence labels in the test sources: {sorted(used - LABELS)}"
    assert "live" not in used, "a test claims live evidence; no authorised live run exists in this repository"

    # and what the runners recorded says the same
    recorded: list[tuple[str, str]] = []
    results = json.loads(text("tests/evidence/results.json"))
    recorded += [(k, str(v.get("evidence"))) for k, v in results["tests"].items()]
    for suite in ("vitest", "playwright"):
        path = ROOT / "tests" / "evidence" / f"{suite}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            recorded += [(f"{suite}:{t.get('title')}", str(t.get("evidence", "local"))) for t in data.get("tests", [])]
    assert recorded
    wrong = [(k, label) for k, label in recorded if not {x.strip() for x in label.split(",")} <= LABELS - {"live"}]
    assert not wrong, f"recorded results with an unknown or live label: {wrong[:5]}"


# ----------------------------------------------------------------------------- the release stage


def test_release_stage_is_stated_once_and_not_above_the_evidence() -> None:
    progress = text("PROGRESS.md")
    stated = re.search(r"^## Release stage\s+\*\*(\w+)\.?\*\*", progress, re.M)
    assert stated, "PROGRESS.md does not state the release stage"
    stage = stated.group(1)
    assert stage in STAGES
    elsewhere = re.findall(r"Release stage: `(\w+)`", text("DEPLOYMENT.md"))
    assert elsewhere == [stage], f"DEPLOYMENT.md states {elsewhere}, PROGRESS.md states {stage}"

    # production stages are reserved for evidenced operation in an authorised target environment; nothing in
    # this repository's evidence is a live run, so neither may be claimed. STAGING_READY needs the installed
    # stack verified away from the development machine, which the recorded runs can show by their venue.
    results = json.loads(text("tests/evidence/results.json"))
    live = [k for k, v in results["tests"].items() if "live" in str(v.get("evidence"))]
    if not live:
        assert stage not in ("PRODUCTION_CANDIDATE", "PRODUCTION_VERIFIED"), f"{stage} is claimed without any live evidence"
    venues = {str(r.get("venue")) for r in results.get("runs", [])}
    if venues <= {"host"}:
        assert stage in ("DEVELOPMENT_ONLY", "FUNCTIONAL_LOCAL_BUILD"), \
            f"{stage} is claimed, but every recorded run was made on the development host"


def test_a_link_to_a_parametrised_test_stands_for_its_recorded_cases() -> None:
    """Regression: R-3.2 linked ``test_adapter_contract``; the records are ``test_adapter_contract[openai]`` ...,
    so the link matched nothing and the requirement could never be derived from its evidence."""
    gd = gen_docs()
    ev = gd.Evidence.__new__(gd.Evidence)
    ev.records = {"a.py::test_x[one]": {}, "a.py::test_x[two]": {}, "a.py::test_xy[one]": {}, "a.py::test_plain": {}}
    assert gd.expand("a.py::test_x", ev) == ["a.py::test_x[one]", "a.py::test_x[two]"]
    assert gd.expand("a.py::test_x[two]", ev) == ["a.py::test_x[two]"]
    assert gd.expand("a.py::test_plain", ev) == ["a.py::test_plain"]
    assert gd.expand("a.py::test_never_run", ev) == ["a.py::test_never_run"]  # still reported as not run


def test_the_installed_applications_settings_never_reach_a_test():
    from cp_api.config import Settings

    assert Settings.model_config["env_file"] is None
    assert Settings().job_feeds == Settings().model_calls == ""
