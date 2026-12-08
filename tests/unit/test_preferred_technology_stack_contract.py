"""Machine-check the accepted MJ-REQ-011 technology-stack contract."""

from __future__ import annotations

import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATHS = (
    "requirements.txt",
    "apps/web/package.json",
    "compose.yml",
    "infra/docker/Dockerfile",
    ".github/workflows/ci.yml",
)


def _contract_inputs() -> dict[str, str]:
    return {
        relative: (ROOT / relative).read_text(encoding="utf-8")
        for relative in CONTRACT_PATHS
    }


def _requirement_names(text: str) -> set[str]:
    names: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        name = re.split(r"[<>=!~\[]", line, maxsplit=1)[0]
        names.add(name.lower().replace("_", "-"))
    return names


def _validate_contract(inputs: dict[str, str]) -> list[str]:
    errors: list[str] = []
    requirements = _requirement_names(inputs["requirements.txt"])
    dockerfile = inputs["infra/docker/Dockerfile"]
    compose = inputs["compose.yml"]
    workflow = inputs[".github/workflows/ci.yml"]

    runtime = re.search(r"^FROM python:(\d+)\.(\d+)(?:[-@]|$)", dockerfile, re.MULTILINE)
    if runtime is None or tuple(map(int, runtime.groups())) < (3, 12):
        errors.append("Python runtime must be 3.12 or newer")
    workflow_versions = re.findall(r"python-version:\s*['\"]?(\d+)\.(\d+)", workflow)
    if not workflow_versions or any(tuple(map(int, version)) < (3, 12) for version in workflow_versions):
        errors.append("CI Python versions must be 3.12 or newer")

    backend = {"fastapi", "pydantic", "sqlalchemy", "alembic"}
    missing_backend = sorted(backend - requirements)
    if missing_backend:
        errors.append("Missing backend dependencies: " + ", ".join(missing_backend))

    try:
        package = json.loads(inputs["apps/web/package.json"])
    except json.JSONDecodeError:
        errors.append("Frontend package manifest must be valid JSON")
    else:
        dependencies = {
            **package.get("dependencies", {}),
            **package.get("devDependencies", {}),
        }
        build = package.get("scripts", {}).get("build", "")
        if "react" not in dependencies or "react-dom" not in dependencies:
            errors.append("Frontend must use React")
        typecheck = package.get("scripts", {}).get("typecheck", "")
        compiles_typescript = ("tsc" in build or
                               ("npm run typecheck" in build and typecheck == "tsc --noEmit"))
        if "typescript" not in dependencies or not compiles_typescript:
            errors.append("Frontend must compile TypeScript")
        if not ({"vite", "next"} & dependencies.keys()):
            errors.append("Frontend must use a mature React architecture")

    if "psycopg" not in requirements:
        errors.append("PostgreSQL driver must be declared")
    if not re.search(r"(?m)^\s{2}postgres:\s*$", compose) or "image: postgres:" not in compose:
        errors.append("Docker Compose must provide PostgreSQL")

    if not {"redis", "rq"}.issubset(requirements):
        errors.append("Redis and RQ must be declared for durable background work")
    redis_block = re.search(
        r"(?ms)^\s{2}redis:\s*$.*?(?=^\s{2}[a-zA-Z0-9_-]+:\s*$|^networks:\s*$)",
        compose,
    )
    if (
        redis_block is None
        or "--appendonly" not in redis_block.group(0)
        or "'yes'" not in redis_block.group(0)
        or "queue:/data" not in redis_block.group(0)
    ):
        errors.append("Docker Compose Redis must persist an append-only queue")
    if "MJOBS_WORKER_QUEUE:" not in compose or "python, -m, workers.main" not in compose:
        errors.append("Docker Compose must run named RQ worker queues")

    if "playwright" not in requirements:
        errors.append("Playwright must be declared")
    if not re.search(r"playwright install\s+--with-deps\s+chromium", dockerfile):
        errors.append("Container image must install Playwright Chromium")
    if "PLAYWRIGHT_BROWSERS_PATH=" not in dockerfile:
        errors.append("Container image must expose the installed browser path")

    if not re.search(r"(?m)^services:\s*$", compose):
        errors.append("compose.yml must define Docker Compose services")
    for service in ("api", "postgres", "redis"):
        if not re.search(rf"(?m)^\s{{2}}{re.escape(service)}:\s*$", compose):
            errors.append(f"Docker Compose must define the {service} service")

    return errors


class PreferredTechnologyStackContractTests(unittest.TestCase):
    def test_repository_declares_the_accepted_preferred_stack(self):
        inputs = _contract_inputs()

        self.assertEqual(_validate_contract(inputs), [])

        with_optional_pgvector = dict(inputs)
        with_optional_pgvector["requirements.txt"] += "\npgvector==0.4.1\n"
        self.assertEqual(_validate_contract(with_optional_pgvector), [])

    def test_contract_rejects_unsupported_stack_regressions(self):
        inputs = _contract_inputs()
        mutations = {
            "python downgrade": (
                "infra/docker/Dockerfile",
                lambda text: text.replace("FROM python:3.12-slim", "FROM python:3.11-slim"),
                "Python runtime must be 3.12 or newer",
            ),
            "missing FastAPI": (
                "requirements.txt",
                lambda text: re.sub(r"(?mi)^fastapi==[^\r\n]+\r?\n", "", text),
                "Missing backend dependencies: fastapi",
            ),
            "missing React": (
                "apps/web/package.json",
                lambda text: text.replace('    "react": "19.3.0",\n', ""),
                "Frontend must use React",
            ),
            "non-durable Redis": (
                "compose.yml",
                lambda text: text.replace("--appendonly, 'yes'", "--appendonly, 'no'"),
                "Docker Compose Redis must persist an append-only queue",
            ),
            "missing Chromium": (
                "infra/docker/Dockerfile",
                lambda text: text.replace("--with-deps chromium", "--with-deps firefox"),
                "Container image must install Playwright Chromium",
            ),
        }

        for name, (path, mutate, expected_error) in mutations.items():
            with self.subTest(name=name):
                changed = dict(inputs)
                changed[path] = mutate(changed[path])
                self.assertIn(expected_error, _validate_contract(changed))


if __name__ == "__main__":
    unittest.main()
