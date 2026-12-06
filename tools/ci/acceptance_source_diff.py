"""Detect changes to the canonical acceptance matrices for conditional CI checks."""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

ACCEPTANCE_SOURCE_PATHS = (
    "planning/CAPABILITY_MATRIX.json",
    "planning/REFERENCE_GAP_MATRIX.json",
)


def has_acceptance_source_path(paths: list[str] | tuple[str, ...] | set[str]) -> bool:
    """Return whether a changed-path collection touches a canonical matrix."""
    normalized = {path.replace("\\", "/") for path in paths}
    return bool(normalized.intersection(ACCEPTANCE_SOURCE_PATHS))


def changed_acceptance_sources(root: Path, base: str, head: str) -> list[str]:
    """List canonical matrix paths changed between two commits; fail closed on Git errors."""
    root = Path(root).resolve()
    result = subprocess.run(
        [
            "git", "diff", "--no-renames", "--name-only", "-z", base, head,
            "--", *ACCEPTANCE_SOURCE_PATHS,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "unknown Git error"
        raise ValueError(f"Git diff failed while checking acceptance sources: {detail}")
    changed = {path for path in result.stdout.split("\0") if path}
    return sorted(changed.intersection(ACCEPTANCE_SOURCE_PATHS))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args(argv)
    try:
        changed = changed_acceptance_sources(args.root, args.base, args.head)
        if args.github_output:
            with args.github_output.open("a", encoding="utf-8", newline="\n") as output:
                output.write(f"changed={'true' if changed else 'false'}\n")
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        print(f"Acceptance source comparison: FAILED: {error}")
        return 2

    print(f"Acceptance sources changed: {'YES' if changed else 'NO'}")
    for path in changed:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
