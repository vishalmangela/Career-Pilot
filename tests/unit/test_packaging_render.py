"""The Helm chart, the plain Kubernetes manifests and the companion's Rust lockfile, checked by the tools that
use them.

None of these tools is needed to develop the application, so each test is skipped with its reason when its tool
is absent. Helm is looked for in ``CP_HELM``, on ``PATH`` and under ``.cache/tools/helm/`` (every version found
is used); kubectl in ``CP_KUBECTL`` and on ``PATH``; cargo in ``CP_CARGO``, on ``PATH`` and under
``.cache/tools/rust/``.

Nothing here talks to a cluster, and nothing is downloaded. A pass means: the chart lints and renders, its
objects refer to each other correctly, and it starts the containers the way the Compose stack of the
installed-stack tests does; cargo accepts the committed lockfile. It does not mean the chart was installed
anywhere, and it does not mean the companion was compiled.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.evidence("local")

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "infrastructure" / "helm" / "careerpilot"
MANIFESTS = ROOT / "infrastructure" / "kubernetes"
COMPOSE = ROOT / "infrastructure" / "docker" / "compose.prod.yml"
CRATE = ROOT / "apps" / "desktop" / "src-tauri"
RUST_HOME = ROOT / ".cache" / "tools" / "rust"

MANAGED = ["--set", "postgres.enabled=false", "--set", "redis.enabled=false",
           "--set-json", 'externalDatabase.cidrs=["10.20.0.5/32"]',
           "--set-json", 'externalRedis.cidrs=["10.20.0.9/32","10.20.0.10/32"]']
CONFIGURATIONS: dict[str, list[str]] = {
    "defaults": [],
    # the variant the CI job renders: managed database and Redis, Temporal, a shared document store, a ServiceMonitor
    "managed services": [*MANAGED, "--set", "temporal.enabled=true", "--set", "persistence.accessMode=ReadWriteMany",
                         "--set", "metrics.serviceMonitor.enabled=true"],
    "managed services, no network policy": ["--set", "postgres.enabled=false", "--set", "redis.enabled=false",
                                            "--set", "networkPolicy.enabled=false"],
    "no converter": ["--set", "converter.enabled=false"],
    "smallest": ["--set", "ingress.enabled=false", "--set", "backup.enabled=false",
                 "--set", "api.autoscaling.enabled=false", "--set", "converter.enabled=false"],
}
WORKLOADS = ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob")
Doc = dict[str, Any]


def run(*cmd: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(c) for c in cmd], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          timeout=180, check=False)


def helm_binaries() -> dict[str, Path]:
    """Every distinct Helm version available here, by its reported version."""
    candidates = [Path(p) for p in (os.environ.get("CP_HELM"), shutil.which("helm")) if p]
    candidates += sorted((ROOT / ".cache" / "tools" / "helm").glob("*/*/helm*"))
    found: dict[str, Path] = {}
    for path in candidates:
        if path.is_file() and path.name in ("helm", "helm.exe"):
            version = run(path, "version", "--short").stdout.strip()
            if version:
                found.setdefault(version, path)
    return found


@pytest.fixture(scope="module")
def helms() -> dict[str, Path]:
    found = helm_binaries()
    if not found:
        pytest.skip("Helm is not installed on this host (CP_HELM, PATH, .cache/tools/helm): the chart was not rendered")
    return found


def render(helm: Path, *flags: str) -> list[Doc]:
    done = run(helm, "template", "careerpilot", CHART, "--namespace", "careerpilot", *flags)
    assert done.returncode == 0, f"helm template {' '.join(flags)} failed:\n{done.stderr[-2000:]}"
    return [d for d in yaml.safe_load_all(done.stdout) if d]


def pod_template(doc: Doc) -> Doc:
    return doc["spec"]["jobTemplate"]["spec"]["template"] if doc["kind"] == "CronJob" else doc["spec"]["template"]


def selects(selector: dict[str, str] | None, labels: dict[str, str]) -> bool:
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def label_selector_selects(selector: Doc, labels: dict[str, str]) -> bool:
    """A Kubernetes label selector: an empty one selects every pod; labels and expressions must all hold."""
    for expression in selector.get("matchExpressions", []):
        present, value = expression["key"] in labels, labels.get(expression["key"])
        holds = {"In": value in expression.get("values", []), "NotIn": value not in expression.get("values", []),
                 "Exists": present, "DoesNotExist": not present}[expression["operator"]]
        if not holds:
            return False
    return all(labels.get(k) == v for k, v in selector.get("matchLabels", {}).items())


def kinds(docs: list[Doc], kind: str) -> dict[str, Doc]:
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == kind}


def cross_reference_problems(docs: list[Doc]) -> list[str]:  # noqa: C901, PLR0912, PLR0915 - one pass, many kinds
    """Everything one rendered object says about another must exist: selectors, names, keys, ports, volumes."""
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for d in docs:
        ident = (d.get("kind", "?"), d.get("metadata", {}).get("name", "?"))
        if "?" in ident or "apiVersion" not in d:
            problems.append(f"object without apiVersion, kind or name: {ident}")
        if ident in seen:
            problems.append(f"rendered twice: {ident}")
        seen.add(ident)

    pods: list[tuple[str, dict[str, str], Doc]] = []
    for d in docs:
        if d["kind"] not in WORKLOADS:
            continue
        owner, template = f"{d['kind']}/{d['metadata']['name']}", pod_template(d)
        labels = template.get("metadata", {}).get("labels", {})
        pods.append((owner, labels, template["spec"]))
        if d["kind"] in ("Deployment", "StatefulSet", "DaemonSet") and not selects(d["spec"]["selector"].get("matchLabels"), labels):
            problems.append(f"{owner}: its selector does not match its own pod labels")
        if d["kind"] == "StatefulSet" and d["spec"].get("serviceName") not in kinds(docs, "Service"):
            problems.append(f"{owner}: governing Service {d['spec'].get('serviceName')} is not rendered")

    configmaps, services = kinds(docs, "ConfigMap"), kinds(docs, "Service")
    claims, accounts = set(kinds(docs, "PersistentVolumeClaim")), set(kinds(docs, "ServiceAccount")) | {"default"}
    mounted: set[str] = set()
    for owner, _labels, spec in pods:
        if spec.get("serviceAccountName", "default") not in accounts:
            problems.append(f"{owner}: ServiceAccount {spec['serviceAccountName']} is not rendered")
        volumes = {v["name"]: v for v in spec.get("volumes", [])}
        if owner.startswith("StatefulSet/"):
            statefulset = kinds(docs, "StatefulSet")[owner.split("/", 1)[1]]
            volumes |= {t["metadata"]["name"]: {} for t in statefulset["spec"].get("volumeClaimTemplates", [])}
        for volume in volumes.values():
            claim = volume.get("persistentVolumeClaim", {}).get("claimName")
            if claim:
                mounted.add(claim)
                if claim not in claims:
                    problems.append(f"{owner}: PersistentVolumeClaim {claim} is not rendered")
            if "configMap" in volume and volume["configMap"]["name"] not in configmaps:
                problems.append(f"{owner}: ConfigMap volume {volume['configMap']['name']} is not rendered")
        for c in spec.get("initContainers", []) + spec.get("containers", []):
            where = f"{owner}/{c['name']}"
            problems += [f"{where}: mounts {m['name']}, which the pod does not define"
                         for m in c.get("volumeMounts", []) if m["name"] not in volumes]
            problems += [f"{where}: envFrom ConfigMap {s['configMapRef']['name']} is not rendered"
                         for s in c.get("envFrom", []) if "configMapRef" in s and s["configMapRef"]["name"] not in configmaps]
            for e in c.get("env", []):
                ref = e.get("valueFrom", {}).get("configMapKeyRef")
                if ref and ref["key"] not in configmaps.get(ref["name"], {}).get("data", {}):
                    problems.append(f"{where}: {e['name']} reads {ref['name']}/{ref['key']}, which is not rendered")
            for probe in ("readinessProbe", "livenessProbe", "startupProbe"):
                port = c.get(probe, {}).get("httpGet", {}).get("port") or c.get(probe, {}).get("tcpSocket", {}).get("port")
                names = {p.get("name") for p in c.get("ports", [])} | {p["containerPort"] for p in c.get("ports", [])}
                if port is not None and port not in names:
                    problems.append(f"{where}: {probe} uses port {port}, which the container does not declare")
    problems += [f"PersistentVolumeClaim/{c} is rendered but no pod mounts it" for c in sorted(claims - mounted)]

    for name, service in services.items():
        targets = [(o, s) for o, labels, s in pods if selects(service["spec"].get("selector"), labels)]
        if not targets:
            problems.append(f"Service/{name}: its selector matches no pod")
        for owner, spec in targets:
            if owner.startswith(("Job/", "CronJob/")):
                problems.append(f"Service/{name}: its selector also matches {owner}")
            declared = {p.get("name") for c in spec["containers"] for p in c.get("ports", [])}
            declared |= {p["containerPort"] for c in spec["containers"] for p in c.get("ports", [])}
            problems += [f"Service/{name}: targetPort {p.get('targetPort', p['port'])} is not a port of {owner}"
                         for p in service["spec"]["ports"] if p.get("targetPort", p["port"]) not in declared]

    for name, ingress in kinds(docs, "Ingress").items():
        for rule in ingress["spec"].get("rules", []):
            for path in rule["http"]["paths"]:
                backend = path["backend"]["service"]
                ports = services.get(backend["name"], {}).get("spec", {}).get("ports", [])
                if not any(backend["port"].get("name") == p.get("name") or backend["port"].get("number") == p["port"] for p in ports):
                    problems.append(f"Ingress/{name}: {path['path']} points at {backend}, which is not rendered")
    for name, hpa in kinds(docs, "HorizontalPodAutoscaler").items():
        target = hpa["spec"]["scaleTargetRef"]
        if target["name"] not in kinds(docs, target["kind"]):
            problems.append(f"HorizontalPodAutoscaler/{name}: {target['kind']}/{target['name']} is not rendered")
    for name, policy in kinds(docs, "NetworkPolicy").items():
        if not any(label_selector_selects(policy["spec"].get("podSelector", {}), labels) for _, labels, _ in pods):
            problems.append(f"NetworkPolicy/{name}: applies to no pod")
        for direction, side in (("ingress", "from"), ("egress", "to")):
            for rule in policy["spec"].get(direction) or []:
                for peer in rule.get(side) or []:
                    wanted = peer.get("podSelector")
                    if wanted and "namespaceSelector" not in peer and not any(label_selector_selects(wanted, labels) for _, labels, _ in pods):
                        problems.append(f"NetworkPolicy/{name}: {direction} peer {wanted} matches no pod")
    for name, monitor in kinds(docs, "ServiceMonitor").items():
        hit = [s for s in services.values() if selects(monitor["spec"]["selector"].get("matchLabels"), s["metadata"].get("labels", {}))]
        named = {p.get("name") for s in hit for p in s["spec"]["ports"]}
        if not hit or any(e.get("port") not in named for e in monitor["spec"]["endpoints"]):
            problems.append(f"ServiceMonitor/{name}: selects no Service port")
    return problems


def containers(docs: list[Doc]) -> dict[str, Doc]:
    """``component/container`` -> container, for every workload."""
    out: dict[str, Doc] = {}
    for d in docs:
        if d["kind"] in WORKLOADS:
            spec = pod_template(d)["spec"]
            component = pod_template(d)["metadata"]["labels"]["app.kubernetes.io/component"]
            out |= {f"{component}/{c['name']}": c for c in spec.get("initContainers", []) + spec["containers"]}
    return out


def test_chart_lints_and_renders_in_each_configuration(helms, evidence_note):
    rendered: dict[str, dict[str, list[Doc]]] = {}
    for version, helm in helms.items():
        lint = run(helm, "lint", "--strict", CHART)
        assert lint.returncode == 0 and "0 chart(s) failed" in lint.stdout, f"helm {version} lint:\n{lint.stdout}{lint.stderr}"
        for name, flags in CONFIGURATIONS.items():
            docs = render(helm, *flags)
            assert docs, f"helm {version}, {name}: nothing rendered"
            assert cross_reference_problems(docs) == [], f"helm {version}, {name}"
            rendered.setdefault(name, {})[version] = docs
    for name, by_version in rendered.items():
        first, *others = by_version.values()
        assert all(other == first for other in others), f"{name}: Helm versions {sorted(by_version)} render different objects"
    evidence_note(helm=sorted(helms), configurations={n: len(next(iter(v.values()))) for n, v in rendered.items()},
                  installed_in_a_cluster=False)


def test_chart_refuses_managed_services_it_could_not_reach(helms):
    """With default-deny policies a managed database is reachable only through the address ranges in the values."""
    for version, helm in helms.items():
        for flag, value in (("postgres.enabled=false", "externalDatabase.cidrs"), ("redis.enabled=false", "externalRedis.cidrs")):
            refused = run(helm, "template", "careerpilot", CHART, "--set", flag)
            assert refused.returncode != 0 and value in refused.stderr, f"helm {version}: {flag} rendered without {value}"

        docs = render(helm, *MANAGED)
        policies = kinds(docs, "NetworkPolicy")
        assert not {n for n in policies if n.endswith(("-postgres", "-redis"))}, "policies for pods that are not rendered"
        database = {"to": [{"ipBlock": {"cidr": "10.20.0.5/32"}}], "ports": [{"protocol": "TCP", "port": 5432}]}
        redis = {"to": [{"ipBlock": {"cidr": "10.20.0.9/32"}}, {"ipBlock": {"cidr": "10.20.0.10/32"}}],
                 "ports": [{"protocol": "TCP", "port": 6379}]}
        for component in ("api", "worker"):
            egress = policies[f"careerpilot-{component}"]["spec"]["egress"]
            assert database in egress and redis in egress, f"helm {version}: {component} cannot reach the managed services"
        assert policies["careerpilot-database-jobs"]["spec"]["egress"] == [database]
        assert redis not in policies["careerpilot-web"]["spec"]["egress"] and policies["careerpilot-converter"]["spec"]["egress"] == []

        open_network = render(helm, "--set", "postgres.enabled=false", "--set", "redis.enabled=false", "--set", "networkPolicy.enabled=false")
        assert not kinds(open_network, "NetworkPolicy")


def test_chart_starts_the_containers_the_way_the_tested_stack_does(helms):
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    dockerfile = (ROOT / "infrastructure" / "docker" / "Dockerfile.python").read_text(encoding="utf-8")
    worker_cmd = json.loads(re.search(r"^FROM runtime AS worker\n(?:.*\n)*?CMD (\[.*\])$", dockerfile, re.M).group(1))
    backup_options = set(re.findall(r'add_argument\("(--[a-z-]+)"', (ROOT / "scripts" / "backup.py").read_text(encoding="utf-8")))
    assert '"--standalone"' in (ROOT / "services" / "worker" / "cp_worker" / "main.py").read_text(encoding="utf-8")
    assert 'ENTRYPOINT ["python3"]' in (ROOT / "infrastructure" / "docker" / "Dockerfile.ops").read_text(encoding="utf-8")

    helm = next(iter(helms.values()))
    docs = render(helm)
    c = containers(docs)
    assert c["migrate/migrate"]["args"] == compose["migrate"]["command"]
    assert c["worker/worker"]["args"] == [*worker_cmd, "--standalone"]
    assert containers(render(helm, "--set", "temporal.enabled=true"))["worker/worker"]["args"] == worker_cmd
    assert "until python -m alembic current" in c["api/wait-for-migrations"]["args"][0]
    assert "command" not in c["api/api"] and "args" not in c["api/api"], "the API must start with the image's own command"
    assert (c["api/api"]["readinessProbe"]["httpGet"]["path"], c["api/api"]["livenessProbe"]["httpGet"]["path"]) == ("/readyz", "/healthz")
    assert [c[k]["ports"][0]["containerPort"] for k in ("api/api", "web/web", "converter/converter")] == [4101, 4100, 4105]

    backup = c["backup/backup"]["args"]
    assert backup[:2] == ["/opt/ops/backup.py", "create"] and {a for a in backup if a.startswith("--")} <= backup_options

    for service in ("postgres", "redis"):
        assert c[f"{service}/{service}"]["image"] == compose[service]["image"], f"{service}: not the image the Compose stack runs"
    start = compose["redis"]["command"][-1].replace("$$", "$").replace("${CP_REDIS_MAXMEMORY:-256mb}", "256mb")
    assert c["redis/redis"]["args"] == [start]

    for name, container in c.items():
        image = container["image"]
        assert "sandbox" not in image, f"{name}: the sandbox must never be part of an installation"
        assert image.startswith("ghcr.io/YOUR-ORG/careerpilot-") or "@sha256:" in image, f"{name}: {image} is not pinned by digest"
        security = container["securityContext"]
        assert security["allowPrivilegeEscalation"] is False and security["capabilities"] == {"drop": ["ALL"]}, name
        assert security.get("readOnlyRootFilesystem") is True or name == "postgres/postgres", f"{name}: writable root filesystem"
    for d in docs:
        if d["kind"] in WORKLOADS:
            spec = pod_template(d)["spec"]
            assert spec["automountServiceAccountToken"] is False, d["metadata"]["name"]
            assert spec["securityContext"]["runAsNonRoot"] is True and spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}

    config = kinds(docs, "ConfigMap")["careerpilot-config"]["data"]
    assert (config["CP_ENV"], config["CP_EXTERNAL_ACTIONS"], config["CP_COOKIE_SECURE"]) == ("production", "disabled", "true")
    assert not kinds(docs, "Secret"), "the chart references a Secret; it must never write one"
    secret_like = re.compile(r"MASTER_KEY|PASSWORD|PASSPHRASE|BOOTSTRAP_TOKEN|_URL$")
    for name, container in c.items():
        for e in container.get("env", []):
            if secret_like.search(e["name"]) and e["name"] != "CP_CONVERTER_URL":
                literal = e.get("value", "")
                assert "secretKeyRef" in e.get("valueFrom", {}) or "$(" in literal, f"{name}: {e['name']} is written into the manifest"


def without_naming_labels(node: Any) -> Any:
    """The chart scopes its selectors by chart and release name; the plain manifests rely on their namespace."""
    if isinstance(node, list):
        return [without_naming_labels(item) for item in node]
    if not isinstance(node, dict):
        return node
    kept = {k: without_naming_labels(v) for k, v in node.items() if k not in ("app.kubernetes.io/name", "app.kubernetes.io/instance")}
    return {k: v for k, v in kept.items() if not (k == "matchLabels" and not v)}


def comparable(docs: list[Doc]) -> dict[str, Any]:
    """What must agree between the chart and the plain manifests, whatever their labels and names look like."""
    view: dict[str, Any] = {}
    for d in docs:
        if d["kind"] in WORKLOADS:
            name = re.sub(r"-\d+$", "", d["metadata"]["name"])       # the chart numbers the migration job by revision
            spec = pod_template(d)["spec"]
            for group in ("initContainers", "containers"):
                for c in spec.get(group, []):
                    view[f"{d['kind']}/{name}/{c['name']}"] = {
                        "image": None if group == "initContainers" else c["image"].rsplit("/", 1)[-1],
                        "command": c.get("command"), "args": c.get("args"),
                        "ports": [(p.get("name"), p["containerPort"]) for p in c.get("ports", [])],
                        "probes": {p: c.get(p) for p in ("readinessProbe", "livenessProbe", "startupProbe")},
                        "environment": sorted(e["name"] for e in c.get("env", [])),
                        "mounts": sorted((m["mountPath"], bool(m.get("readOnly"))) for m in c.get("volumeMounts", [])),
                        "security": c.get("securityContext"), "resources": c.get("resources"),
                    }
            view[f"{d['kind']}/{name}/pod"] = {"security": spec.get("securityContext"), "token": spec.get("automountServiceAccountToken")}
        elif d["kind"] == "Service":
            view[f"Service/{d['metadata']['name']}"] = [(p.get("name"), p["port"], p.get("targetPort")) for p in d["spec"]["ports"]]
        elif d["kind"] == "Ingress":
            view["Ingress"] = [(p["path"], p["pathType"], p["backend"]["service"]) for r in d["spec"]["rules"] for p in r["http"]["paths"]]
        elif d["kind"] == "PersistentVolumeClaim":
            view[f"PersistentVolumeClaim/{d['metadata']['name']}"] = d["spec"]
        elif d["kind"] == "NetworkPolicy":
            spec = without_naming_labels(d["spec"])      # the order of rules carries no meaning
            spec |= {side: sorted(spec[side], key=lambda rule: json.dumps(rule, sort_keys=True)) for side in ("ingress", "egress") if side in spec}
            view[f"NetworkPolicy/{d['metadata']['name'].removeprefix('careerpilot-')}"] = spec
    return view


def test_plain_manifests_build_with_kubectl_and_agree_with_the_chart(helms, evidence_note):
    kubectl = os.environ.get("CP_KUBECTL") or shutil.which("kubectl")
    if not kubectl:
        pytest.skip("kubectl is not installed on this host: the plain manifests were not built")
    built = run(kubectl, "kustomize", MANIFESTS)
    assert built.returncode == 0, built.stderr[-2000:]
    manifests = [d for d in yaml.safe_load_all(built.stdout) if d]
    assert cross_reference_problems(manifests) == []

    chart, plain = comparable(render(next(iter(helms.values())))), comparable(manifests)
    assert sorted(chart) == sorted(plain), "the chart and the plain manifests install different objects"
    # The chart hands every application container the same connection settings; the plain manifests hand each
    # one only what it reads. Nothing the manifests set may be missing from the chart.
    for key in chart:
        if isinstance(chart[key], dict) and "environment" in chart[key]:
            ours, theirs = set(chart[key].pop("environment")), set(plain[key].pop("environment"))
            assert theirs <= ours and theirs - {"CP_BOOTSTRAP_TOKEN", "CP_REDIS_URL", "REDIS_PASSWORD"} == ours - {
                "CP_BOOTSTRAP_TOKEN", "CP_REDIS_URL", "REDIS_PASSWORD"}, f"{key}: environment differs: {sorted(ours ^ theirs)}"
    different = {k: (chart[k], plain[k]) for k in chart if chart[k] != plain[k]}
    assert not different, f"the chart and the plain manifests disagree on {sorted(different)}: {json.dumps(different, default=str)[:1500]}"

    chart_config = kinds(render(next(iter(helms.values()))), "ConfigMap")["careerpilot-config"]["data"]
    plain_config = kinds(manifests, "ConfigMap")["careerpilot-config"]["data"]
    assert {k: v for k, v in chart_config.items() if plain_config.get(k, v) != v} == {}, "the two ConfigMaps disagree on a shared key"
    version = run(kubectl, "version", "--client").stdout.strip().splitlines()
    evidence_note(kubectl=version[0] if version else "", objects=len(manifests), compared=len(chart), applied_to_a_cluster=False)


def cargo_command() -> tuple[Path, dict[str, str]] | None:
    """cargo and the environment it needs. The copy under ``.cache/tools/rust`` is not on PATH and keeps its
    toolchain and its registry there."""
    for candidate in (os.environ.get("CP_CARGO"), shutil.which("cargo")):
        if candidate and Path(candidate).is_file():
            return Path(candidate), dict(os.environ)
    for name in ("cargo.exe", "cargo"):
        local = RUST_HOME / "cargo" / "bin" / name
        if local.is_file():
            return local, os.environ | {"RUSTUP_HOME": str(RUST_HOME / "rustup"), "CARGO_HOME": str(RUST_HOME / "cargo")}
    return None


def test_cargo_accepts_the_committed_rust_lockfile(evidence_note):
    """Regression: the companion's Rust crates were not locked at all, so every build could resolve different
    versions. With ``--locked`` cargo refuses a lockfile that would have to change for Cargo.toml as it stands.
    The test runs offline: it never downloads a crate, and is skipped where the sources are not already there."""
    found = cargo_command()
    if found is None:
        pytest.skip("cargo is not installed on this host (CP_CARGO, PATH, .cache/tools/rust): Cargo.lock was compared "
                    "with Cargo.toml by structure only (tests/unit/test_project_records.py)")
    cargo, env = found

    def call(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(cargo), *args], cwd=ROOT, env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=300, check=False)

    version = call("--version").stdout.strip()
    assert version.startswith("cargo "), f"{cargo} did not answer as cargo: {version!r}"
    manifest = str(CRATE / "Cargo.toml")
    done = call("metadata", "--locked", "--offline", "--format-version", "1", "--manifest-path", manifest)
    if done.returncode != 0 and "--locked" not in done.stderr and "--offline" in done.stderr:
        pytest.skip(f"{version}: the crate sources are not on this machine and this test does not download them "
                    "(`cargo fetch --locked` fills the cache)")
    assert done.returncode == 0, f"cargo refuses the committed lockfile:\n{done.stderr[-1500:]}"
    resolved = {(p["name"], p["version"]) for p in json.loads(done.stdout)["packages"]}
    locked = {(p["name"], p["version"]) for p in tomllib.loads((CRATE / "Cargo.lock").read_text(encoding="utf-8"))["package"]}
    assert resolved == locked, f"cargo resolves other packages than the lockfile names: {sorted(resolved ^ locked)[:10]}"

    # rustfmt parses both source files; a syntax error or a drift from rustfmt.toml fails here
    formatted = "rustfmt is not installed"
    if call("fmt", "--version").returncode == 0:
        check = call("fmt", "--check", "--manifest-path", manifest)
        assert check.returncode == 0, f"cargo fmt --check:\n{check.stdout[-1500:]}{check.stderr[-500:]}"
        formatted = "cargo fmt --check passed"
    tauri = sorted(v for n, v in locked if n == "tauri")
    evidence_note(cargo=version, packages_locked=len(locked), tauri=", ".join(tauri), sources=formatted, compiled=False,
                  not_compiled_because="this test compiles nothing; whether the crate builds is the installer build's result")
