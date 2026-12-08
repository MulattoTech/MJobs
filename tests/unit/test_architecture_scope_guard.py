"""MJ-REQ-258: local, read-only tripwire against unreviewed architecture expansion.

Known deployment/dependency signatures are policy evidence, not arbitrary-word
bans or a proof against obfuscated programs. Ordinary specs, job skills and
source strings may discuss these technologies. A genuinely needed new platform
requires explicit architecture review, not weakening this guard silently.
"""
import ast
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tomllib
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml


PLATFORMS = {
    "kubernetes", "k8s", "helm", "istio", "linkerd", "servicemesh", "kafka",
    "consensus", "distributedconsensus", "raft", "paxos", "etcd", "zookeeper", "consul", "eventsourcing", "eventstore",
    "enterpriseorchestrator", "enterpriseorchestration", "nomad", "temporal",
    "airflow", "dagster", "prefect",
}
DEPENDENCIES = {
    "kubernetes", "pyhelm", "helm", "kafka", "kafka-python", "kafkajs",
    "confluent-kafka", "aiokafka", "etcd3", "etcd3gw", "pysyncobj", "kazoo",
    "python-consul", "consul", "eventsourcing", "esdbclient", "temporalio",
    "apache-airflow", "airflow", "dagster", "prefect", "nomad", "python-nomad",
}
COMMAND = re.compile(r"^(?:kubectl|helm|istioctl|linkerd|nomad|temporal|airflow)(?:\s|$)", re.I)
IMAGE = re.compile(
    r"(?:^|[/_.:-])(?:kafka|cp-kafka|redpanda|etcd|zookeeper|consul|eventstore|"
    r"temporalio|temporal|airflow|dagster|prefect|nomad|istio|linkerd)(?:$|[/_.:@-])", re.I)
INTEREST = re.compile(
    r"kube|k8s|helm|istio|linkerd|kafka|redpanda|etcd|zookeeper|consul|raft|pysyncobj|kazoo|"
    r"event.?sourc|eventstore|esdbclient|temporal|airflow|dagster|prefect|nomad|apiversion|"
    r"\.(?:Values|Chart|Release)\b", re.I)


def _dependency(value):
    name = re.split(r"[\s\[<>=!~;]", value.strip().lower(), maxsplit=1)[0]
    # Distribution aliases use PEP 503 normalization, not substring matching.
    return (re.sub(r"[-_.]+", "-", name) in DEPENDENCIES
            or name.startswith(("@temporalio/", "@kubernetes/", "@eventstore/")))


def _version_spec(value):
    return isinstance(value, str) and bool(re.fullmatch(
        r"\*|[<>=!~^]*v?\d[\w.*+!<>=~^, -]*", value.strip()))


def _package_spec(value):
    """Pipfile specs and Pipenv lock records, not arbitrary description text."""
    if isinstance(value, str):
        return _version_spec(value)
    return isinstance(value, dict) and (
        _version_spec(value.get("version"))
        or any(isinstance(value.get(key), str) and value[key].strip()
               for key in ("git", "hg", "svn", "bzr", "path", "file")))


def _structured_reasons(value):
    reasons = set()
    if isinstance(value, dict):
        keys = {str(key).casefold(): item for key, item in value.items()}
        if "apiversion" in keys and "kind" in keys:
            reasons.add("Kubernetes-style resource")
        if {"apiversion", "name", "version"} <= keys.keys():
            reasons.add("Helm chart metadata")
        for key, item in keys.items():
            if key == "image" and isinstance(item, str) and IMAGE.search(item):
                reasons.add("platform container image")
            if key in {"dependencies", "devdependencies", "optionaldependencies", "peerdependencies", "requires"}:
                names = item.keys() if isinstance(item, dict) else item if isinstance(item, list) else []
                if any(isinstance(name, str) and _dependency(name) for name in names):
                    reasons.add("platform dependency")
            if key in {"packages", "dev-packages", "default", "develop"} and isinstance(item, dict):
                if any(_dependency(str(name)) and _package_spec(spec) for name, spec in item.items()):
                    reasons.add("Python package dependency")
            if key == "package" and isinstance(item, list):
                if any(isinstance(record, dict) and isinstance(record.get("name"), str)
                       and _dependency(record["name"]) and _version_spec(record.get("version"))
                       for record in item):
                    reasons.add("locked Python package dependency")
            if "node_modules/" in key and _dependency(key.rsplit("node_modules/", 1)[1]):
                reasons.add("locked platform dependency")
            if re.match(r"^(?:kafka[_.-]|etcd[_.-]|zookeeper[_.-]|consul[_.-]|eventstore[_.-]|temporal[_.-]|raft[_.-])", key):
                reasons.add("platform configuration")
            reasons.update(_structured_reasons(item))
    elif isinstance(value, list):
        for item in value:
            reasons.update(_structured_reasons(item))
    return reasons


def _python_reasons(tree):
    reasons = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [(node.module or "").split(".")[0]] if not node.level else []
        else:
            names = []
        if any(_dependency(name) for name in names):
            reasons.add("platform import")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            if (isinstance(node.func.value, ast.Name)
                    and (node.func.value.id, node.func.attr) in {
                        ("subprocess", "run"), ("subprocess", "Popen"), ("subprocess", "call"),
                        ("subprocess", "check_call"), ("subprocess", "check_output"), ("os", "system")}):
                try:
                    command = ast.literal_eval(node.args[0])
                except (ValueError, TypeError):
                    continue
                first = command[0] if isinstance(command, (list, tuple)) and command else command
                if isinstance(first, str) and COMMAND.match(first.strip()):
                    reasons.add("platform deployment command")
    return reasons


def architecture_violations(path, text):
    """Classify known assets, including manifests hidden under another suffix."""
    path = PurePosixPath(path.replace("\\", "/").casefold())
    reasons = set()
    prose = path.suffix in {".md", ".rst"}
    asset_suffix = any(suffix in {".yaml", ".yml", ".json", ".toml", ".hcl", ".tf"}
                       for suffix in path.suffixes)
    if not prose or asset_suffix:
        components = (*path.parts[:-1], path.name.split(".")[0])
        if any(re.sub(r"[^a-z0-9]", "", part) in PLATFORMS
               or (asset_suffix and set(re.split(r"[-_]", part)) & PLATFORMS)
               for part in components):
            reasons.add("platform asset path")
    if re.match(r"^(?:chart\.ya?ml|kustomization\.ya?ml)(?:\.|$)", path.name):
        reasons.add("deployment manifest filename")
    if ".nomad" in path.suffixes:
        reasons.add("enterprise orchestration filename")
    text = text.lstrip("\ufeff")
    if not INTEREST.search(text):
        return sorted(reasons)
    if prose:
        # Fenced documentation examples are not deployable assets. Bare YAML
        # disguised as Markdown still goes through structural checks below.
        text = re.sub(r"(?ms)^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[^\n]*$", "", text)
    try:
        reasons.update(_structured_reasons(json.loads(text)))
    except (ValueError, RecursionError):
        pass
    # Parse by structure, not filename: Pipfile syntax can also be valid Python
    # (a list expression followed by assignments) when renamed to a .py file.
    try:
        reasons.update(_structured_reasons(tomllib.loads(text)))
    except tomllib.TOMLDecodeError:
        pass
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            pass  # A renamed manifest is not made safe by a .py extension.
        else:
            annotations = {node.target.id.casefold() for node in tree.body
                           if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)}
            if {"apiversion", "kind"} <= annotations:
                reasons.add("Kubernetes-style resource")
            reasons.update(_python_reasons(tree))
            return sorted(reasons)  # Do not mistake fixture strings/docstrings for programs.
    if re.search(r"{{-?\s*\.(?:Values|Chart|Release)\b", text):
        reasons.add("Helm template")
    if re.search(r"(?im)^\s*(?:[-]\s*)?(?:apiVersion|kind|image|dependencies|services|jobs)\s*:", text):
        try:
            for document in yaml.load_all(text, Loader=yaml.BaseLoader):
                reasons.update(_structured_reasons(document))
        except (yaml.YAMLError, RecursionError):
            # Invalid/template YAML must not disable the paired resource marker.
            if (re.search(r"(?im)^\s*apiVersion\s*:", text)
                    and re.search(r"(?im)^\s*kind\s*:", text)):
                reasons.add("Kubernetes-style resource")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        command = re.sub(r"^(?:-\s*)?run:\s*|^&\s*", "", stripped)
        if COMMAND.match(command) and set(command.split()[1:]) & {
                "apply", "create", "replace", "delete", "rollout", "install", "upgrade",
                "template", "uninstall", "repo", "dependency", "inject", "run", "server", "start"}:
            reasons.add("platform deployment command")
        if re.match(r'^(?:resource|provider)\s+["\'](?:kubernetes(?:_[\w]+)?|helm(?:_[\w]+)?|nomad(?:_[\w]+)?)["\']', stripped, re.I):
            reasons.add("platform infrastructure declaration")
        if re.match(r'^(?:[-]\s*)?["\']?(?:KAFKA[_\.-]|ETCD[_\.-]|ZOOKEEPER[_\.-]|CONSUL[_\.-]|EVENTSTORE[_\.-]|TEMPORAL[_\.-]|RAFT[_\.-])[\w.-]+["\']?\s*[:=]', stripped, re.I):
            reasons.add("platform configuration")
        image = re.match(r"(?:FROM\s+(?:--\S+\s+)?|image\s*:\s*)[\"']?(\S+)", stripped, re.I)
        if image and IMAGE.search(image.group(1)):
            reasons.add("platform container image")
        if re.match(r"(?:docker|podman)\s+(?:run|create|pull)\s", command) and any(
                IMAGE.search(token) for token in command.split()[2:]):
            reasons.add("platform container invocation")
        # Bare/versioned requirements only: a prose sentence is not a dependency.
        dependency_context = (not prose and (re.search(r"[<>=!~]", stripped)
                              or re.search(r"requirements|dependencies", path.name)))
        if dependency_context and re.fullmatch(r"[\w@/.-]+(?:\[[\w,.-]+\])?(?:[<>=!~]+[^\s;]+)?(?:\s*;.*)?", stripped) and _dependency(stripped):
            reasons.add("platform dependency")
        module = re.match(r"(?:import\s+(?:.*?\s+from\s+)?|(?:(?:const|let|var)\s+.*?=\s*)?require\()[\"']([^\"']+)", stripped)
        if module and _dependency(module.group(1)):
            reasons.add("platform import")
        install = re.search(r"\b(?:pip3?|npm|pnpm|yarn)\s+(?:install|add)\s+(.+)", stripped)
        if not prose and install and any(_dependency(token.strip("\"'"))
                                        for token in install.group(1).split()):
            reasons.add("platform dependency installation")
    return sorted(reasons)


def repository_violations(root):
    """Inspect tracked working-tree files only; never crawl caches or run assets."""
    result = subprocess.run(
        ["git", "-c", f"safe.directory={root}", "-C", str(root), "ls-files", "-z"],
        check=True, capture_output=True,
    )
    problems = []
    for name in sorted(set(result.stdout.decode("utf-8").split("\0")) - {""}):
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            problems.append(f"{name}: tracked path escapes regular-file inspection")
            continue
        if not path.is_file():
            problems.append(f"{name}: tracked file missing")
            continue
        raw = path.read_bytes()
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16")
        else:
            text = raw.decode("utf-8-sig", errors="replace") if b"\0" not in raw else ""
        problems.extend(f"{name}: {reason}" for reason in architecture_violations(name, text))
    return problems


@pytest.mark.parametrize("path,text", [
    ("infra/nested/k8s/service.yaml", "placeholder"),
    ("ops/nested/KUBERNETES/resource.YAML.disabled", "placeholder"),
    ("infra/charts/app/Chart.yaml", "name: app\n"),
    ("ops/nested/Chart.yaml.backup", "name: app\n"),
    ("infra/helm/app/values.yml", "replicas: 1\n"),
    ("ops/service-mesh/config.ini", "enabled=true\n"),
    ("infra/nested/consensus/settings.conf", "enabled=true\n"),
    ("infra/event-sourcing/config.ini", "enabled=true\n"),
    ("infra/enterprise-orchestrator/config.ini", "enabled=true\n"),
    ("ops/plain.txt", "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: app\n"),
    ("assets/renamed.py", "apiVersion: v1\nkind: Service\nmetadata:\n  name: api\n"),
    ("assets/resource.bin", '{"apiVersion":"v1","kind":"Pod","metadata":{"name":"app"}}'),
    ("ops/manifest.yaml.disabled", "apiVersion: networking.istio.io/v1\nkind: VirtualService\n"),
    ("ops/policy.txt", "apiVersion: policy.linkerd.io/v1beta1\nkind: Server\n"),
    ("ops/settings.txt", "apiVersion: v2\nname: app\nversion: 0.1.0\ntype: application\n"),
    ("ops/renamed.tpl.disabled", "replicas: {{ .Values.replicas }}\n"),
    ("ops/cluster.data", "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\n"),
    ("compose.override.yml", "services:\n  queue:\n    image: bitnami/kafka:3.8\n"),
    ("ops/service.json.old", '{"services":{"broker":{"image":"confluentinc/cp-kafka:7"}}}'),
    ("ops/service.ini", "image: docker.io/bitnami/etcd:3.5\n"),
    ("ops/service.txt", "image: eventstore/eventstore:24\n"),
    ("ops/service.txt", "image: temporalio/auto-setup:1\n"),
    ("infra/nested/Dockerfile.worker", "FROM apache/airflow:2.10\n"),
    ("ops/container.txt", "FROM hashicorp/consul:1\n"),
    ("ops/dependencies.txt.old", "kafka-python==2.0.2\n"),
    ("ops/dependencies.data", "eventsourcing>=9\n"),
    ("ops/dependencies.data", "temporalio==1.8\n"),
    ("ops/package.json.bak", '{"dependencies":{"kafkajs":"^2.2.4"}}'),
    ("ops/project.toml.old", 'dependencies = ["confluent-kafka>=2"]\n'),
    ("services/new_queue.py", "from aiokafka import AIOKafkaProducer\n"),
    ("services/workflow.py", "import temporalio.client\n"),
    ("services/coordination.py", "import pysyncobj\n"),
    ("services/event_log.py", "from eventsourcing.application import Application\n"),
    ("apps/web/queue.ts", 'import { Kafka } from "kafkajs";\n'),
    ("scripts/release.sh", "#!/bin/sh\nkubectl apply -f anything.txt\n"),
    ("scripts/release.ps1", "& helm upgrade app chart\n"),
    (".github/workflows/release.yml", "steps:\n  - run: nomad run app.hcl\n"),
    ("scripts/deploy.py", "import subprocess\nsubprocess.run(['kubectl', 'apply', '-f', 'x'])\n"),
    ("ops/deploy-k8s.yaml.disabled", "placeholder"),
    ("ops/deep/Chart.yml.template.md", "placeholder"),
    ("infra/resource.txt", 'resource "kubernetes_deployment" "api" {}\n'),
    ("infra/provider.txt", 'provider "helm" {}\n'),
    ("infra/env.conf", "KAFKA_BOOTSTRAP_SERVERS=broker:9092\n"),
    ("infra/cluster.ini", "raft_enabled = true\n"),
    ("infra/store.conf", "EVENTSTORE_CONNECTION_STRING=esdb://store:2113\n"),
    ("infra/workflow.conf", "TEMPORAL_ADDRESS=workflow:7233\n"),
    ("infra/manifest.data", "\ufeffapiVersion: v1\nkind: ConfigMap\n"),
    ("infra/resources.data", '{"items":[{"apiVersion":"apps/v1","kind":"Deployment"}]}'),
    ("ops/package-lock.data", '{"packages":{"node_modules/kafkajs":{"version":"2"}}}'),
    ("ops/dependencies.txt.bak", "kafka-python\n"),
    ("infra/Dockerfile", "RUN python -m pip install confluent-kafka\n"),
    ("scripts/setup.sh", "npm install kafkajs\n"),
    ("apps/web/events.ts", 'import "kafkajs";\n'),
    ("apps/web/events.js", 'require("kafkajs");\n'),
    ("ops/minimal.py", "apiVersion: v1\nkind: Pod\n"),
    ("ops/minimal.py", '{"apiVersion":"v1","kind":"Service"}'),
    ("ops/cluster/raft/state.conf", "enabled=true\n"),
    ("ops/workload.nomad.disabled", 'job "app" {}\n'),
    ("scripts/start.sh", "docker run --rm bitnami/kafka:3\n"),
])
def test_rejects_unapproved_nested_renamed_and_structured_assets(path, text):
    assert architecture_violations(path, text), path


@pytest.mark.parametrize("path,text", [
    ("compose.yml", "services:\n  api:\n    image: mjobs-local:spine\n  postgres:\n    image: postgres:17\n  redis:\n    image: redis:7\n"),
    ("infra/docker/Dockerfile", "FROM python:3.12-slim\nRUN python -m compileall apps\n"),
    ("docs/spec/operations.md", "Do not introduce Kubernetes, Helm, service mesh, Kafka, consensus or event sourcing without genuine need.\n"),
    ("docs/kubernetes.md", "A Kubernetes skill in a job is not a deployment.\n"),
    ("docs/terms.md", "Kubernetes\nKafka\nHelm\n"),
    ("data/skills.txt", "Kubernetes\nKafka\nHelm\n"),
    ("docs/spec.md", "Example, not an asset:\n```yaml\napiVersion: v1\nkind: Pod\n```\n"),
    ("services/skills.py", 'SKILLS = ["Kubernetes", "Kafka", "Helm"]\n'),
    ("tests/unit/example.py", 'EXAMPLE = "apiVersion: v1\\nkind: Pod\\n"\n'),
    ("services/resolution.py", '"""Consensus here means agreement of evidence, not a cluster."""\ndef resolve():\n    return "event sourcing"\n'),
    ("apps/web/skills.ts", 'const skills = ["Kubernetes", "Kafka"];\n'),
    ("data/job.json", '{"title":"Kafka engineer","skills":["Kubernetes","Helm"]}'),
    ("requirements.txt", "redis==5.2.0\nrq==2.1.0\n"),
    ("scripts/notes.sh", "# kubectl is intentionally not used\necho 'Do not deploy Kafka'\n"),
])
def test_allows_compose_and_ordinary_source_or_spec_mentions(path, text):
    assert architecture_violations(path, text) == []


@pytest.mark.parametrize("path_template", ["{name}", "infra/nested/{name}.backup", "assets/{name}.py", "fixtures/renamed.data"])
@pytest.mark.parametrize("filename,text", [
    ("Pipfile", '[packages]\nkafka = "*"\n'),
    ("Pipfile", '[dev-packages]\naiokafka = {version = ">=0.10", markers = "python_version >= \'3.11\'"}\n'),
    ("Pipfile", '[packages.kafka]\nversion = "*"\n'),
    ("Pipfile", '[packages]\nKafka_Python = {path = "./vendor/client", editable = true}\n'),
    ("Pipfile.lock", '{"_meta":{},"default":{"kafka":{"version":"==1.3.5","hashes":[]}},"develop":{}}'),
    ("Pipfile.lock", '{"_meta":{},"default":{},"develop":{"aiokafka":{"version":"==0.10.0"}}}'),
    ("Pipfile.lock", '{"_meta":{},"default":{"kafka":{"git":"https://example.invalid/client.git","ref":"abc"}}}'),
    ("poetry.lock", '[[package]]\nname = "kafka"\nversion = "1.3.5"\ndescription = "Kafka client"\n'),
    ("poetry.lock", '[[package]]\nname = "redis"\nversion = "5.2.0"\n\n[[package]]\nname = "aiokafka"\nversion = "0.10.0"\n'),
])
def test_rejects_structured_python_package_manifests_and_locks(path_template, filename, text):
    assert architecture_violations(path_template.format(name=filename), text)


@pytest.mark.parametrize("path,text", [
    ("Pipfile", '[packages]\nredis = "*"\n[dev-packages]\npytest = {version = ">=8"}\n'),
    ("Pipfile.lock", '{"_meta":{},"default":{"redis":{"version":"==5.2.0"}},"develop":{}}'),
    ("poetry.lock", '[[package]]\nname = "redis"\nversion = "5.2.0"\ndescription = "Not Kafka"\n'),
    ("data/labels.json", '{"name":"Kafka","version":"1.0","default":"Kafka","packages":["Kafka skills"]}'),
    ("data/catalogue.json", '{"packages":{"kafka":{"description":"Job skill"}},"default":{"kafka":{"label":"Job skill"}}}'),
    ("data/labels.toml", 'name = "Kafka"\nversion = "1.0"\n[packages]\nkafka = "a job skill, not a dependency"\n'),
    ("docs/lockfiles.md", 'Pipfile.lock and poetry.lock may mention Kafka.\n```toml\n[packages]\nkafka = "*"\n```\n'),
    ("tests/fixtures.py", 'EXAMPLE = \'[packages]\\nkafka = "*"\\n\'\n'),
])
def test_package_schema_checks_preserve_safe_dependencies_and_prose(path, text):
    assert architecture_violations(path, text) == []


@pytest.mark.parametrize("alias", ["confluent.kafka", "Confluent._-Kafka", "confluent___kafka"])
@pytest.mark.parametrize("path_template", ["{name}", "infra/nested/{name}.backup", "fixtures/renamed.data"])
@pytest.mark.parametrize("filename,template", [
    ("requirements.txt", "{alias}==2.6.0\n"),
    ("Pipfile", '[packages]\n"{alias}" = "*"\n'),
    ("Pipfile.lock", '{{"default":{{"{alias}":{{"version":"==2.6.0"}}}},"develop":{{}}}}'),
    ("poetry.lock", '[[package]]\nname = "{alias}"\nversion = "2.6.0"\n'),
])
def test_rejects_normalized_dependency_aliases(alias, path_template, filename, template):
    assert architecture_violations(path_template.format(name=filename), template.format(alias=alias))


@pytest.mark.parametrize("name", ["confluent.kafkax", "my.confluent.kafka", "confluent.kafka.tools"])
def test_normalization_does_not_match_near_names(name):
    assert architecture_violations("requirements.txt", f"{name}==2.6.0\n") == []
    assert architecture_violations("Pipfile", f'[packages]\n"{name}" = "*"\n') == []
    assert architecture_violations("Pipfile.lock", json.dumps({"default": {name: {"version": "==2.6.0"}}})) == []
    assert architecture_violations("poetry.lock", f'[[package]]\nname = "{name}"\nversion = "2.6.0"\n') == []


def test_repository_has_no_unapproved_architecture_assets():
    root = Path(__file__).resolve().parents[2]
    assert repository_violations(root) == []


def test_scan_uses_tracked_paths_not_untracked_caches_and_reports_sorted(tmp_path):
    (tmp_path / "untracked-kafka.yaml").write_text("image: bitnami/kafka:3\n", encoding="utf-8")
    (tmp_path / "z.data").write_text("apiVersion: v1\nkind: Pod\n", encoding="utf-16")
    (tmp_path / "a.data").write_text("image: bitnami/kafka:3\n", encoding="utf-8-sig")
    result = SimpleNamespace(stdout=b"z.data\0a.data\0z.data\0")
    with patch.object(subprocess, "run", return_value=result) as run:
        problems = repository_violations(tmp_path)
    assert problems == ["a.data: platform container image", "z.data: Kubernetes-style resource"]
    assert run.call_args.args[0][-2:] == ["ls-files", "-z"]
    assert run.call_args.kwargs == {"check": True, "capture_output": True}


def test_git_inventory_failure_is_not_an_empty_pass(tmp_path):
    with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "git")):
        with pytest.raises(subprocess.CalledProcessError):
            repository_violations(tmp_path)


def test_missing_tracked_file_is_not_an_empty_pass(tmp_path):
    with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=b"missing.yml\0")):
        assert repository_violations(tmp_path) == ["missing.yml: tracked file missing"]
