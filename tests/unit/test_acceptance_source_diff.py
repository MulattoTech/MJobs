from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.ci.acceptance_source_diff import (
    ACCEPTANCE_SOURCE_PATHS,
    changed_acceptance_sources,
    main,
)


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class AcceptanceSourceDiffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "config", "user.name", "Test")
        planning = self.root / "planning"
        planning.mkdir()
        for name in (
            "CAPABILITY_MATRIX.json",
            "REFERENCE_GAP_MATRIX.json",
            "IMPLEMENTATION_STATE.json",
        ):
            (planning / name).write_text("base\n", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        self.base = git(self.root, "rev-parse", "HEAD")

    def commit(self, message: str) -> str:
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", message)
        return git(self.root, "rev-parse", "HEAD")

    def test_non_acceptance_progress_changes_do_not_trigger_dashboard_check(self):
        (self.root / "planning/IMPLEMENTATION_STATE.json").write_text(
            "milestone advanced\n", encoding="utf-8"
        )
        (self.root / ".github").mkdir()
        (self.root / ".github/ci.yml").write_text("workflow changed\n", encoding="utf-8")
        head = self.commit("record progress without changing acceptance")

        self.assertEqual(changed_acceptance_sources(self.root, self.base, head), [])

    def test_each_authoritative_acceptance_matrix_triggers_dashboard_check(self):
        for path in ACCEPTANCE_SOURCE_PATHS:
            with self.subTest(path=path):
                target = self.root / path
                target.write_text("acceptance changed\n", encoding="utf-8")
                head = self.commit(f"change {Path(path).name}")

                self.assertIn(path, changed_acceptance_sources(self.root, self.base, head))

    def test_deleting_an_acceptance_matrix_triggers_dashboard_check(self):
        path = "planning/REFERENCE_GAP_MATRIX.json"
        (self.root / path).unlink()
        head = self.commit("remove acceptance matrix")

        self.assertIn(path, changed_acceptance_sources(self.root, self.base, head))

    def test_invalid_git_comparison_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Git diff failed"):
            changed_acceptance_sources(self.root, "missing-base", "HEAD")

    def test_cli_reports_boolean_to_github_output(self):
        output = self.root / "github-output.txt"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            result = main([
                "--root", str(self.root), "--base", self.base, "--head", "HEAD",
                "--github-output", str(output),
            ])

        self.assertEqual(result, 0)
        self.assertEqual(output.read_text(encoding="utf-8"), "changed=false\n")
        self.assertIn("Acceptance sources changed: NO", stdout.getvalue())

        (self.root / ACCEPTANCE_SOURCE_PATHS[0]).write_text("changed\n", encoding="utf-8")
        head = self.commit("change canonical acceptance")
        with contextlib.redirect_stdout(io.StringIO()):
            result = main([
                "--root", str(self.root), "--base", self.base, "--head", head,
                "--github-output", str(output),
            ])

        self.assertEqual(result, 0)
        self.assertEqual(output.read_text(encoding="utf-8").splitlines(), [
            "changed=false", "changed=true",
        ])


if __name__ == "__main__":
    unittest.main()
