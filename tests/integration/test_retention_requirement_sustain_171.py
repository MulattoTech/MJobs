"""MJ-REQ-170: real temporary-filesystem retention and preservation oracle.

No scheduler, service, browser, network, or real applicant files are used.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services.privacy import transient_retention as retention


CATEGORIES = (
    ("DEBUG_SCREENSHOT", "screens", "capture-*.png", "capture-old.png"),
    ("TEMP_HTML", "html", "page-*.html", "page-old.html"),
    ("RAW_PAYLOAD", "raw", "raw-*.json", "raw-old.json"),
    ("BROWSER_ARTIFACT", "browser", "trace-*.zip", "trace-old.zip"),
    ("GENERATED_TEMPORARY", "generated", "draft-*.tmp", "draft-old.tmp"),
    ("ROTATED_LOG", "logs", "worker.log.*", "worker.log.1"),
)


class RetentionRequirementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mjobs-retention-oracle-")
        self.addCleanup(self.temp.cleanup)
        self.fixture = Path(self.temp.name).resolve()
        self.root = self.fixture / "managed"
        self.root.mkdir()
        self.now = datetime(2026, 10, 24, 12, tzinfo=timezone.utc)
        self.rules = [{"id": folder, "category": category,
                       "relative_root": f"transient/{folder}", "pattern": pattern,
                       "max_age_days": 5} for category, folder, pattern, _name in CATEGORIES]
        self.protected = {}
        for relative in ("applications/history.json", "resumes/original.pdf",
                         "documents/final.docx", "db/application.sqlite",
                         "credentials/provider.enc"):
            path = self.write(self.root / relative, data=b"synthetic protected bytes\x00\xff")
            self.protected[path] = path.read_bytes()

    def write(self, path, *, age=6, data=b"synthetic transient content"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        timestamp = (self.now - timedelta(days=age)).timestamp()
        os.utime(path, (timestamp, timestamp))
        return path

    def sweep(self, rules=None, **options):
        return retention.run_transient_retention(
            self.root, self.rules if rules is None else rules,
            allowed_roots=[self.root], now=self.now, **options,
        )

    def assert_private_summary(self, result, *private_values):
        encoded = json.dumps(result)
        for value in (str(self.fixture), str(self.root), "synthetic protected bytes", *private_values):
            self.assertNotIn(value, encoded)

    def assert_protected(self):
        for path, expected in self.protected.items():
            self.assertEqual(path.read_bytes(), expected, str(path.relative_to(self.root)))

    def test_six_categories_dry_run_strict_age_prune_and_repeat_preserve_core_bytes(self):
        expired, survivors = {}, {}
        for category, folder, _pattern, name in CATEGORIES:
            managed = self.root / "transient" / folder
            old = self.write(managed / name, data=category.encode())
            expired[category] = old
            for age, prefix in ((5, "boundary"), (4, "fresh")):
                # Keep each basename matching its category's allowlist pattern.
                sibling = name.replace("old", prefix) if "old" in name else f"worker.log.{prefix}"
                path = self.write(managed / sibling, age=age)
                survivors[path] = path.read_bytes()
            for path in (managed / "unknown.keep", managed / "nested" / name):
                self.write(path)
                survivors[path] = path.read_bytes()
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns)
                  for path in self.root.rglob("*") if path.is_file()}
        preview = self.sweep()
        self.assertEqual((preview["status"], preview["candidate_count"], preview["removed_count"]),
                         ("OK", 6, 0))
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mtime_ns)
                                  for path in self.root.rglob("*") if path.is_file()})
        result = self.sweep(dry_run=False)
        self.assertEqual((result["status"], result["candidate_count"], result["removed_count"]),
                         ("OK", 6, 6))
        self.assertEqual(result["removed_bytes"], sum(len(category.encode()) for category in expired))
        for category, path in expired.items():
            with self.subTest(category=category):
                self.assertFalse(path.exists())
                self.assertEqual(result["by_category"][category], {
                    "candidate_count": 1, "removed_count": 1,
                    "candidate_bytes": len(category.encode()), "removed_bytes": len(category.encode()),
                })
        for path, expected in survivors.items():
            self.assertEqual(path.read_bytes(), expected)
        repeated = self.sweep(dry_run=False)
        self.assertEqual((repeated["status"], repeated["candidate_count"], repeated["removed_count"]),
                         ("OK", 0, 0))
        self.assert_protected()
        for summary in (preview, result, repeated):
            self.assert_private_summary(summary, *(path.name for path in expired.values()))

    def test_invalid_or_protected_rule_blocks_entire_sweep_before_valid_candidate_deletion(self):
        old = self.write(self.root / "transient/screens/capture-old.png")
        relatives = ("../outside", "transient/../../outside", "transient\\screens", "/outside",
                     "C:/outside", "transient/./screens", "transient//screens",
                     "applications/history", "RESUMES", "documents", "db", "credentials")
        for relative in relatives:
            with self.subTest(relative=relative):
                invalid = {**self.rules[1], "relative_root": relative}
                result = self.sweep([self.rules[0], invalid], dry_run=False)
                self.assertEqual((result["status"], result["removed_count"]), ("BLOCKED", 0))
                self.assertEqual(result["errors"], ["INVALID_RULE"])
                self.assertTrue(old.exists())
                self.assert_protected()
                self.assert_private_summary(result, relative)

    def test_sibling_root_with_shared_prefix_is_outside_allowlist(self):
        outside = self.fixture / "managed-outside"
        sentinel = self.write(outside / "transient/screens/capture-old.png")
        result = retention.run_transient_retention(
            outside, self.rules, allowed_roots=[self.root], now=self.now, dry_run=False)
        self.assertEqual(result["errors"], ["ROOT_NOT_ALLOWLISTED"])
        self.assertEqual((result["status"], result["removed_count"]), ("BLOCKED", 0))
        self.assertEqual(sentinel.read_bytes(), b"synthetic transient content")
        self.assert_private_summary(result, str(outside))
        self.assert_protected()

    def test_native_symlink_candidate_blocks_sweep_and_preserves_outside_target(self):
        outside = self.write(self.fixture / "outside-private.bin")
        link = self.root / "transient/screens/capture-link.png"
        link.parent.mkdir(parents=True)
        old = self.write(link.parent / "capture-old.png")
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Native symlinks unavailable: {type(error).__name__}")
        result = self.sweep(dry_run=False)
        self.assertEqual((result["status"], result["removed_count"]), ("BLOCKED", 0))
        self.assertEqual(result["errors"], ["UNSAFE_PATH"])
        self.assertTrue(link.is_symlink())
        self.assertTrue(old.exists())
        self.assertEqual(outside.read_bytes(), b"synthetic transient content")
        self.assert_private_summary(result, outside.name, link.name)
        self.assert_protected()

    def test_reported_symlink_at_root_ancestor_or_candidate_fails_closed(self):
        old = self.write(self.root / "transient/screens/capture-old.png")
        original = Path.is_symlink
        for flagged in (self.root, old.parent, old):
            with self.subTest(location=flagged.relative_to(self.root)):
                with patch.object(Path, "is_symlink", lambda path: path == flagged or original(path)):
                    result = self.sweep(dry_run=False)
                self.assertEqual((result["status"], result["removed_count"]), ("BLOCKED", 0))
                self.assertEqual(result["errors"], ["UNSAFE_ROOT" if flagged == self.root else "UNSAFE_PATH"])
                self.assertTrue(old.exists())
                self.assert_private_summary(result, old.name)
                self.assert_protected()

    def test_reported_junction_ancestor_fails_closed_before_pruning(self):
        old = self.write(self.root / "transient/screens/capture-old.png")
        # Simulate the platform's junction flag, not the retention decision.
        junction = self.root / "transient"
        original = getattr(Path, "is_junction", lambda path: False)
        with patch.object(Path, "is_junction", lambda path: path == junction or original(path), create=True):
            result = self.sweep(dry_run=False)
        self.assertEqual((result["status"], result["removed_count"]), ("BLOCKED", 0))
        self.assertEqual(result["errors"], ["UNSAFE_PATH"])
        self.assertTrue(old.exists())
        self.assert_private_summary(result)
        self.assert_protected()

    def test_changed_after_scan_is_not_deleted_or_reported_as_removed(self):
        old = self.write(self.root / "transient/screens/capture-old.png", data=b"old")
        original = retention._is_reparse_point
        checks = 0

        def change_before_prune(path):
            nonlocal checks
            if path == old:
                checks += 1
                if checks == 2:
                    old.write_bytes(b"new content written after scan")
            return original(path)

        with patch.object(retention, "_is_reparse_point", side_effect=change_before_prune):
            result = self.sweep(dry_run=False)
        self.assertEqual(checks, 2)
        self.assertEqual(result["errors"], ["FILE_CHANGED"])
        self.assertEqual((result["status"], result["candidate_count"], result["removed_count"]),
                         ("BLOCKED", 1, 0))
        self.assertEqual(result["candidate_bytes"], 3)
        self.assertEqual(result["removed_bytes"], 0)
        self.assertEqual(old.read_bytes(), b"new content written after scan")
        self.assert_private_summary(result, old.name, "new content written after scan")
        self.assert_protected()
