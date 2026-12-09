"""MJ-REQ-280 static admission contracts; never execute npm or contact a service.

Passing these checks proves configuration/discovery only, not lint, formatting,
TypeScript compilation or component behavior. Missing tooling is intentionally
RED, not skipped or xfailed. Production config is outside this task's ownership.
"""

import json
from pathlib import Path
import re
import shlex
import unittest


ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "apps" / "web"
STRICT_FLAGS = (
    "noImplicitAny", "noImplicitThis", "strictNullChecks",
    "strictFunctionTypes", "strictBindCallApply", "strictPropertyInitialization",
    "strictBuiltinIteratorReturn", "useUnknownInCatchVariables", "alwaysStrict",
)


def strict_options(options):
    return options.get("strict") is True and not any(
        options.get(flag) is False for flag in STRICT_FLAGS
    )


def local_check_command(command, kind):
    """Inspect a finite allowlist without executing shell or package commands."""
    if not isinstance(command, str) or re.search(r"[;|\x60$<>\r\n]", command):
        return False
    chained = {
        "build": {"tsc --noEmit && vite build", "npm run typecheck && vite build"},
        "lint": {"eslint src vite.config.ts scripts *.config.mjs && node scripts/lint.mjs"},
    }
    if command.strip() in chained.get(kind, set()):
        return True
    if "&" in command:
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    allowed = {
        "test": [["vitest", "run"]],
        "typecheck": [["tsc", "--noEmit"]],
        "quality": [["node", "--test", "scripts/quality-checks.mjs"]],
        "lint": [["eslint", "."], ["eslint", "src"],
                 ["eslint", ".", "--max-warnings", "0"],
                 ["eslint", "src", "--max-warnings", "0"]],
        "format": [["prettier", "--check", "."], ["prettier", "--check", "src"],
                   ["prettier", "--check", "scripts", "*.config.mjs"]],
    }
    return words in allowed.get(kind, [])


def default_test_discovery(config):
    """Admit absent test overrides or an object containing only coverage settings.

    This is a conservative token check of the reviewed static configuration,
    not execution or a general JavaScript parser. Coverage include/exclude lists
    do not alter component test discovery; sibling test filters require review.
    """
    tokens = re.findall(
        r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[A-Za-z_$][A-Za-z0-9_$]*|[^\s]""",
        config,
    )
    tokens = [token for token in tokens if not token.startswith(("//", "/*"))]
    positions = [i for i, token in enumerate(tokens[:-1])
                 if token in {"test", "'test'", '"test"'} and tokens[i + 1] == ":"]
    if not positions:
        return True
    if len(positions) != 1:
        return False
    i = positions[0] + 2
    if tokens[i:i + 4] != ["{", "coverage", ":", "{"]:
        return False
    depth = 1
    j = i + 4
    while j < len(tokens) and depth:
        depth += (tokens[j] == "{") - (tokens[j] == "}")
        j += 1
    if depth:
        return False
    if j < len(tokens) and tokens[j] == ",":
        j += 1
    return j < len(tokens) and tokens[j] == "}"


class TypeScriptQualityContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = json.loads((WEB / "package.json").read_text(encoding="utf-8"))
        cls.tsconfig = json.loads((WEB / "tsconfig.json").read_text(encoding="utf-8"))
        cls.scripts = cls.package.get("scripts", {})
        cls.dependencies = {
            **cls.package.get("dependencies", {}),
            **cls.package.get("devDependencies", {}),
        }

    def test_strict_typescript_covers_components_without_relaxed_strict_flags(self):
        self.assertTrue(strict_options(self.tsconfig.get("compilerOptions", {})))
        self.assertIn("src", self.tsconfig.get("include", []))
        self.assertNotIn("extends", self.tsconfig, "Resolve inherited config before admission")
        self.assertFalse(self.tsconfig.get("exclude"), "Audit excluded source before admission")
        self.assertIn("typescript", self.dependencies)

    def test_lint_script_is_local_nonfixing_and_finite(self):
        self.assertTrue(local_check_command(self.scripts.get("lint"), "lint"),
                        "Missing/rejected lint script: require local non-fixing ESLint")

    def test_formatter_check_script_is_local_nonwriting_and_finite(self):
        command = self.scripts.get("format:check", self.scripts.get("format-check"))
        self.assertTrue(local_check_command(command, "format"),
                        "Missing/rejected format-check script: require Prettier --check")

    def test_component_test_script_is_one_shot(self):
        self.assertTrue(local_check_command(self.scripts.get("test"), "test"))
        self.assertIn("vitest", self.dependencies)

    def test_build_script_typechecks_before_bundling(self):
        self.assertTrue(local_check_command(self.scripts.get("build"), "build"))
        self.assertIn("vite", self.dependencies)

    def test_delegated_typecheck_and_quality_self_test_are_local_and_finite(self):
        self.assertTrue(local_check_command(self.scripts.get("typecheck"), "typecheck"))
        self.assertTrue(local_check_command(self.scripts.get("quality:test"), "quality"))
        self.assertTrue((WEB / "scripts/lint.mjs").is_file())
        self.assertTrue((WEB / "scripts/quality-checks.mjs").is_file())

    def test_quality_scripts_do_not_have_implicit_lifecycle_hooks(self):
        for script in ("lint", "format:check", "format-check", "test", "typecheck", "quality:test", "build"):
            for prefix in ("pre", "post"):
                with self.subTest(script=script, prefix=prefix):
                    self.assertNotIn(prefix + script, self.scripts)

    def test_eslint_dependency_is_declared(self):
        self.assertIn("eslint", self.dependencies, "ESLint must be a declared local dependency")

    def test_eslint_config_exists(self):
        names = ("eslint.config.js", "eslint.config.mjs", "eslint.config.cjs",
                 "eslint.config.ts", ".eslintrc", ".eslintrc.json", ".eslintrc.cjs")
        self.assertTrue(any((directory / name).is_file()
                            for directory in (WEB, ROOT) for name in names)
                        or bool(self.package.get("eslintConfig")),
                        "No declared ESLint configuration; existence alone is not runtime proof")

    def test_formatter_dependency_is_declared(self):
        self.assertIn("prettier", self.dependencies, "Prettier must be a declared local dependency")

    def test_formatter_config_exists(self):
        names = (".prettierrc", ".prettierrc.json", ".prettierrc.yml", ".prettierrc.yaml",
                 ".prettierrc.js", ".prettierrc.cjs", "prettier.config.js",
                 "prettier.config.cjs", "prettier.config.mjs")
        self.assertTrue(any((directory / name).is_file()
                            for directory in (WEB, ROOT) for name in names)
                        or bool(self.package.get("prettier")),
                        "No declared formatter configuration")

    def test_component_tests_are_discoverable_by_default_vitest_patterns(self):
        config = (WEB / "vite.config.ts").read_text(encoding="utf-8")
        self.assertTrue(default_test_discovery(config),
                        "Explicit test filters require discovery-contract review")
        candidates = sorted((WEB / "src").rglob("*.test.tsx"))
        components = []
        for path in candidates:
            content = path.read_text(encoding="utf-8")
            if ("from 'vitest'" in content or 'from "vitest"' in content) and (
                "react-dom" in content or "@testing-library/react" in content
            ):
                components.append(path)
        self.assertTrue(components, "No discoverable React component test found")


class QualityOracleNegativeControls(unittest.TestCase):
    def test_strict_oracle_rejects_disabled_and_overridden_modes(self):
        self.assertTrue(strict_options({"strict": True}))
        for options in ({}, {"strict": False}, {"strict": "true"},
                        {"strict": True, "strictNullChecks": False}):
            with self.subTest(options=options):
                self.assertFalse(strict_options(options))

    def test_script_oracle_accepts_local_one_shot_commands(self):
        for kind, command in (("lint", "eslint ."), ("format", "prettier --check ."),
                              ("test", "vitest run"),
                              ("build", "tsc --noEmit && vite build"),
                              ("build", "npm run typecheck && vite build"),
                              ("lint", "eslint src vite.config.ts scripts *.config.mjs && node scripts/lint.mjs"),
                              ("format", "prettier --check scripts *.config.mjs"),
                              ("typecheck", "tsc --noEmit"),
                              ("quality", "node --test scripts/quality-checks.mjs")):
            with self.subTest(kind=kind):
                self.assertTrue(local_check_command(command, kind))

    def test_script_oracle_rejects_network_watch_mutation_and_shell_fallbacks(self):
        for command in (None, "", "npx eslint .", "npm install", "vitest",
                        "vitest --watch", "vitest run || true", "eslint . --fix",
                        "prettier --write .", "curl https://example.invalid",
                        "eslint .; echo pass", "eslint . && npm install",
                        "vite build", "tsc --noEmit || vite build",
                        "npm run typecheck && npm install", "node --watch scripts/quality-checks.mjs",
                        "tsc --noEmit && curl https://example.invalid",
                        "eslint src vite.config.ts scripts *.config.mjs && node -e evil"):
            for kind in ("lint", "format", "test", "build", "typecheck", "quality"):
                with self.subTest(command=command, kind=kind):
                    self.assertFalse(local_check_command(command, kind))


    def test_discovery_oracle_distinguishes_coverage_from_test_filters(self):
        self.assertTrue(default_test_discovery("export default defineConfig({})"))
        self.assertTrue(default_test_discovery(
            "test: {coverage: {include: ['src/x.tsx'], exclude: ['**/*.test.*']},}"))
        for config in ("test: {include: ['nothing']}", "test: {exclude: ['**/*']}",
                       "test: {coverage: {}, include: ['nothing']}",
                       "test: {coverage: {}, exclude: ['**/*']}",
                       "test: custom", "test: {...custom}",
                       "test: {coverage: {}}, test: {include: ['nothing']}"):
            with self.subTest(config=config):
                self.assertFalse(default_test_discovery(config))
